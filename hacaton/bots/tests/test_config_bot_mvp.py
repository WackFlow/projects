"""MVP-тесты бота-конфигуратора Этапа 5 (без реальных запросов в Telegram)."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from bots.common import config as bot_config
from bots.common.engine_client import EngineClient, EngineError
from bots.telegram_config import main as config_main

_KEEP = object()
_EMOJI_RE = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f000-\U0001f2ff\ufe0f\u200d]"
)


def _assert_no_emoji(text: str) -> None:
    match = _EMOJI_RE.search(text)
    assert match is None, f"emoji in user text: {text!r}"


class FakeMessage:
    def __init__(
        self,
        text: str = "",
        *,
        user_id: int = 1001,
        username: str | None = "owner",
        full_name: str = "Владелец Организации",
        chat_type: str = "private",
    ) -> None:
        self.text = text
        self.chat = SimpleNamespace(type=chat_type, id=user_id)
        self.from_user = SimpleNamespace(
            id=user_id,
            username=username,
            first_name=full_name.split()[0] if full_name else None,
            last_name=None,
            full_name=full_name,
        )
        self.answers: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.fail_edit = False

    async def answer(
        self,
        text: str,
        *,
        reply_markup: Any = None,
        parse_mode: str | None = None,
        **kwargs: Any,
    ) -> Any:
        self.answers.append(
            {
                "text": str(text),
                "reply_markup": reply_markup,
                "parse_mode": parse_mode,
                **kwargs,
            }
        )
        return SimpleNamespace(message_id=len(self.answers))

    async def edit_text(
        self,
        text: str,
        *,
        reply_markup: Any = _KEEP,
        parse_mode: str | None = None,
        **kwargs: Any,
    ) -> Any:
        if self.fail_edit:
            raise RuntimeError("message can't be edited")
        self.edits.append(
            {
                "text": str(text),
                "reply_markup": None if reply_markup is _KEEP else reply_markup,
                "has_reply_markup": reply_markup is not _KEEP,
                "parse_mode": parse_mode,
                **kwargs,
            }
        )
        return self

    @property
    def last_answer_text(self) -> str:
        assert self.answers, "нет ответов бота"
        return self.answers[-1]["text"]

    @property
    def last_edit_text(self) -> str:
        assert self.edits, "нет отредактированных сообщений"
        return self.edits[-1]["text"]


class FakeCallback:
    def __init__(
        self,
        data: str,
        *,
        message: FakeMessage | None = None,
        user_id: int = 1001,
        username: str | None = "owner",
        full_name: str = "Владелец Организации",
        chat_type: str = "private",
    ) -> None:
        self.data = data
        self.message: FakeMessage | None = message or FakeMessage(
            user_id=user_id,
            username=username,
            full_name=full_name,
            chat_type=chat_type,
        )
        self.from_user = SimpleNamespace(
            id=user_id,
            username=username,
            first_name=full_name.split()[0] if full_name else None,
            last_name=None,
            full_name=full_name,
        )
        self.answers: list[Any] = []
        self.answer_kwargs: list[dict[str, Any]] = []

    async def answer(self, text: str | None = None, **kwargs: Any) -> bool:
        self.answers.append(text)
        self.answer_kwargs.append(kwargs)
        return True


class FakeBot:
    def __init__(self) -> None:
        self.commands: list[Any] = []
        self.sent_messages: list[dict[str, Any]] = []
        self.send_errors: dict[int, Exception] = {}

    async def set_my_commands(self, commands: list[Any]) -> bool:
        self.commands = list(commands)
        return True

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> Any:
        error = self.send_errors.get(chat_id)
        if error is not None:
            raise error
        self.sent_messages.append({"chat_id": chat_id, "text": text, **kwargs})
        return SimpleNamespace(message_id=len(self.sent_messages))


def _buttons(markup: Any) -> list[Any]:
    if markup is None:
        return []
    rows = getattr(markup, "inline_keyboard", None) or []
    return [button for row in rows for button in row]


def _callback_datas(markup: Any) -> list[str | None]:
    return [getattr(button, "callback_data", None) for button in _buttons(markup)]


def _button_texts(markup: Any) -> list[str]:
    return [button.text for button in _buttons(markup)]


def _button_urls(markup: Any) -> list[str | None]:
    return [getattr(button, "url", None) for button in _buttons(markup)]


def _settings(
    *,
    brand_name: str = "EasyContur",
    moderator_username: str = "EasyConturMod_bot",
    superadmin_ids: tuple[int, ...] = (),
) -> Any:
    return SimpleNamespace(
        brand_name=brand_name,
        engine_base_url="http://engine.test",
        internal_token="test-internal-token",
        public_url="https://panel.easycontur.ru",
        telegram_moderator_bot_token="",
        telegram_config_bot_token="",
        telegram_support_bot_token="",
        telegram_moderator_bot_username=moderator_username,
        telegram_config_bot_username="EasyContur_app",
        telegram_support_bot_username="EasyConturHelp_bot",
        bots_dry_run=False,
        superadmin_ids=superadmin_ids,
    )


def _start_response(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "user_id": 77,
        "org": {
            "id": 1,
            "name": "ООО Ромашка",
            "slug": "romashka",
            "status": "approved",
            "role": "owner",
            "is_demo": False,
            "is_active": True,
        },
        "role": "owner",
        "brand": "EasyContur",
        "approval_required": False,
        "panel_link": "https://panel.easycontur.ru/magic/start-link",
        "panel_url": "https://panel.easycontur.ru",
        "is_superadmin": False,
        "organizations": [
            {
                "id": 1,
                "name": "ООО Ромашка",
                "slug": "romashka",
                "status": "approved",
                "role": "owner",
                "is_demo": False,
                "is_active": True,
            }
        ],
        "active_org_id": 1,
        "expires_in": 300,
    }
    payload.update(overrides)
    return payload


class FakeEngineClient:
    """Фейковый движок: эмулирует контракт, одноразовость токенов и кодов."""

    def __init__(self) -> None:
        self.start_calls: list[dict[str, Any]] = []
        self.confirm_calls: list[dict[str, Any]] = []
        self.code_calls: list[dict[str, Any]] = []
        self.link_calls: list[dict[str, Any]] = []
        self.panel_calls: list[dict[str, Any]] = []
        self.org_calls: list[dict[str, Any]] = []
        self.create_org_calls: list[dict[str, Any]] = []
        self.select_org_calls: list[dict[str, Any]] = []
        self.decision_calls: list[dict[str, Any]] = []
        self.notification_pending_calls: list[int] = []
        self.notification_result_calls: list[dict[str, Any]] = []
        self.notification_pending_items: list[dict[str, Any]] = []
        self.errors: dict[str, Exception] = {}
        self.start_response = _start_response()
        self.link_response: dict[str, Any] = {
            "code": "LINK123",
            "expires_in": 86400,
            "deep_link": "https://t.me/EasyConturMod_bot?start=chat_LINK123",
            "command_hint": "/link LINK123",
            "moderator_bot_username": "EasyConturMod_bot",
        }
        self.panel_response: dict[str, Any] = {
            "panel_link": "https://panel.easycontur.ru/magic/one-time-token",
            "expires_in": 300,
        }
        self.auth_tokens: dict[str, dict[str, Any]] = {}
        self._code_counter = 0
        self.active_codes: dict[int, str] = {}
        self.organizations: list[dict[str, Any]] = [
            {
                "id": 1,
                "name": "ООО Ромашка",
                "slug": "romashka",
                "status": "approved",
                "role": "owner",
                "is_demo": False,
                "is_active": True,
            },
            {
                "id": 2,
                "name": "ИП Лютик",
                "slug": "lutik",
                "status": "pending",
                "role": "owner",
                "is_demo": False,
                "is_active": False,
            },
        ]
        self.active_org_id: int | None = 1
        self._next_org_id = 3

    def add_auth_token(
        self,
        token: str,
        *,
        purpose: str = "login",
        expired: bool = False,
        expected_telegram_id: int | None = None,
    ) -> None:
        self.auth_tokens[token] = {
            "purpose": purpose,
            "used": False,
            "expired": expired,
            "expected_telegram_id": expected_telegram_id,
        }

    def consume_auth_code(self, telegram_id: int, code: str) -> bool:
        """Проверяет и погашает 6-значный код в фейковом движке."""
        if self.active_codes.get(telegram_id) != code:
            return False
        del self.active_codes[telegram_id]
        return True

    async def config_start(
        self, telegram_id: int, username: str | None, name: str | None
    ) -> dict[str, Any]:
        self.start_calls.append({"telegram_id": telegram_id, "username": username, "name": name})
        if "config_start" in self.errors:
            raise self.errors["config_start"]
        return copy.deepcopy(self.start_response)

    async def confirm_auth_deeplink(
        self,
        auth_token: str,
        telegram_id: int,
        username: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        self.confirm_calls.append(
            {
                "auth_token": auth_token,
                "telegram_id": telegram_id,
                "username": username,
                "name": name,
            }
        )
        if "confirm_auth_deeplink" in self.errors:
            raise self.errors["confirm_auth_deeplink"]
        record = self.auth_tokens.get(auth_token)
        if record is None:
            raise EngineError("Ссылка подтверждения недействительна", 400)
        if record.get("expired"):
            raise EngineError("Срок действия ссылки истёк", 400)
        if record.get("used"):
            raise EngineError("Ссылка уже использована", 400)
        expected = record.get("expected_telegram_id")
        if expected is not None and expected != telegram_id:
            raise EngineError("Ссылка привязана к другому аккаунту", 409)
        record["used"] = True
        return {
            "ok": True,
            "purpose": record.get("purpose"),
            "user_id": 77,
            "org": {"id": 1, "name": "ООО Ромашка"},
        }

    async def issue_auth_code(
        self,
        telegram_id: int,
        username: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        self.code_calls.append({"telegram_id": telegram_id, "username": username, "name": name})
        if "issue_auth_code" in self.errors:
            raise self.errors["issue_auth_code"]
        self._code_counter += 1
        code = f"{100000 + self._code_counter:06d}"
        self.active_codes[telegram_id] = code
        return {"code": code, "expires_in": 300}

    async def config_chat_link_code(self, telegram_id: int) -> dict[str, Any]:
        self.link_calls.append({"telegram_id": telegram_id})
        if "config_chat_link_code" in self.errors:
            raise self.errors["config_chat_link_code"]
        return copy.deepcopy(self.link_response)

    async def config_magic_link(self, telegram_id: int) -> dict[str, Any]:
        self.panel_calls.append({"telegram_id": telegram_id})
        if "config_magic_link" in self.errors:
            raise self.errors["config_magic_link"]
        return copy.deepcopy(self.panel_response)

    async def config_organizations(self, telegram_id: int) -> dict[str, Any]:
        self.org_calls.append({"telegram_id": telegram_id})
        if "config_organizations" in self.errors:
            raise self.errors["config_organizations"]
        active = self._active_org()
        return {
            "active_org_id": self.active_org_id,
            "organizations": copy.deepcopy(self.organizations),
            "org": copy.deepcopy(active) if active else None,
        }

    async def config_create_organization(self, telegram_id: int, name: str) -> dict[str, Any]:
        self.create_org_calls.append({"telegram_id": telegram_id, "name": name})
        if "config_create_organization" in self.errors:
            raise self.errors["config_create_organization"]
        org = {
            "id": self._next_org_id,
            "name": name,
            "slug": f"org-{self._next_org_id}",
            "status": "pending",
            "role": "owner",
            "is_demo": False,
            "is_active": False,
        }
        self._next_org_id += 1
        self.organizations.append(org)
        return {"ok": True, "org": copy.deepcopy(org)}

    async def config_select_organization(self, telegram_id: int, org_id: int) -> dict[str, Any]:
        self.select_org_calls.append({"telegram_id": telegram_id, "org_id": org_id})
        if "config_select_organization" in self.errors:
            raise self.errors["config_select_organization"]
        target = next((org for org in self.organizations if org.get("id") == org_id), None)
        if target is None:
            raise EngineError("Организация не найдена", 404)
        for org in self.organizations:
            org["is_active"] = org.get("id") == org_id
        self.active_org_id = org_id
        return {"ok": True, "active_org_id": org_id, "org": copy.deepcopy(target)}

    async def config_organization_decision(
        self, org_id: int, telegram_id: int, decision: str
    ) -> dict[str, Any]:
        self.decision_calls.append(
            {"org_id": org_id, "telegram_id": telegram_id, "decision": decision}
        )
        if "config_organization_decision" in self.errors:
            raise self.errors["config_organization_decision"]
        target = next((org for org in self.organizations if org.get("id") == org_id), None)
        status = "approved" if decision == "approve" else "rejected"
        if target is not None:
            target["status"] = status
        return {
            "ok": True,
            "id": org_id,
            "org_id": org_id,
            "status": status,
            "decision": decision,
            "org": copy.deepcopy(target)
            or {
                "id": org_id,
                "name": f"Организация #{org_id}",
                "slug": f"org-{org_id}",
                "status": status,
                "is_demo": False,
            },
            "message": "Организация одобрена" if decision == "approve" else "Организация отклонена",
        }

    async def notifications_pending(self, limit: int = 50) -> dict[str, Any]:
        self.notification_pending_calls.append(limit)
        if "notifications_pending" in self.errors:
            raise self.errors["notifications_pending"]
        return {"items": copy.deepcopy(self.notification_pending_items[:limit])}

    async def notification_result(
        self, notification_id: int, ok: bool, error: str = ""
    ) -> dict[str, Any]:
        self.notification_result_calls.append({"id": notification_id, "ok": ok, "error": error})
        if "notification_result" in self.errors:
            raise self.errors["notification_result"]
        return {"ok": True, "id": notification_id, "status": "sent" if ok else "pending"}

    def _active_org(self) -> dict[str, Any] | None:
        for org in self.organizations:
            if org.get("id") == self.active_org_id:
                return org
        return None


# --- /start ---


@pytest.mark.asyncio
async def test_start_registers_user_shows_org_and_menu() -> None:
    client = FakeEngineClient()
    message = FakeMessage("/start")
    await config_main.handle_start(message, client, _settings())  # type: ignore[arg-type]

    assert client.start_calls == [
        {
            "telegram_id": 1001,
            "username": "owner",
            "name": "Владелец Организации",
        }
    ]
    text = message.last_answer_text
    assert "EasyContur" in text
    assert "ООО Ромашка #1" in text
    assert "Telegram ID: ***" in text and "1001" not in text
    assert "/myorgs" in text and "/chats" in text
    assert "Суперадмин платформы" not in text
    markup = message.answers[-1]["reply_markup"]
    datas = _callback_datas(markup)
    assert "cfg:code" in datas
    assert "cfg:connect" in datas
    assert "cfg:panel" in datas
    assert "cfg:org" in datas
    assert all("superadmin" not in (url or "") for url in _button_urls(markup))


@pytest.mark.asyncio
async def test_start_superadmin_from_response_shows_mark_and_panel_button() -> None:
    client = FakeEngineClient()
    client.start_response = _start_response(is_superadmin=True)
    message = FakeMessage("/start")
    await config_main.handle_start(message, client, _settings())  # type: ignore[arg-type]

    text = message.last_answer_text
    assert "Суперадмин платформы" in text
    assert "https://panel.easycontur.ru/superadmin" in text
    urls = _button_urls(message.answers[-1]["reply_markup"])
    assert "https://panel.easycontur.ru/superadmin" in urls


@pytest.mark.asyncio
async def test_start_superadmin_from_settings_ids() -> None:
    client = FakeEngineClient()
    settings = _settings(superadmin_ids=(1001,))
    message = FakeMessage("/start")
    await config_main.handle_start(message, client, settings)  # type: ignore[arg-type]

    assert "Суперадмин платформы" in message.last_answer_text
    urls = _button_urls(message.answers[-1]["reply_markup"])
    assert "https://panel.easycontur.ru/superadmin" in urls


@pytest.mark.asyncio
async def test_start_engine_error_is_handled() -> None:
    client = FakeEngineClient()
    client.errors["config_start"] = EngineError("База недоступна", 503)
    message = FakeMessage("/start")
    await config_main.handle_start(message, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось запустить Конфигуратор" in message.last_answer_text
    assert "База недоступна" in message.last_answer_text


# --- auth_<token> ---


@pytest.mark.asyncio
async def test_start_auth_payload_shows_confirm_button_without_confirming() -> None:
    token = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcde"
    client = FakeEngineClient()
    message = FakeMessage(f"/start auth_{token}")
    await config_main.handle_start(message, client, _settings())  # type: ignore[arg-type]

    assert client.confirm_calls == []
    assert client.start_calls == []
    text = message.last_answer_text
    assert "Подтвердите вход / верификацию" in text
    markup = message.answers[-1]["reply_markup"]
    buttons = _buttons(markup)
    assert len(buttons) == 1
    assert "Подтвердить вход / верификацию" in buttons[0].text
    assert buttons[0].callback_data == f"authconfirm:{token}"
    assert len(buttons[0].callback_data.encode("utf-8")) <= 64


@pytest.mark.asyncio
async def test_auth_confirm_callback_success_then_reuse_error() -> None:
    token = "valid-token-1"
    client = FakeEngineClient()
    client.add_auth_token(token, purpose="login")
    callback_message = FakeMessage()
    callback = FakeCallback(
        f"authconfirm:{token}",
        message=callback_message,
        user_id=1001,
        username="owner",
        full_name="Владелец Организации",
    )
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]

    assert callback.answers
    assert client.confirm_calls == [
        {
            "auth_token": token,
            "telegram_id": 1001,
            "username": "owner",
            "name": "Владелец Организации",
        }
    ]
    assert "Готово" in callback_message.last_edit_text
    assert "вход" in callback_message.last_edit_text
    assert callback_message.edits[-1]["has_reply_markup"] is True
    assert callback_message.edits[-1]["reply_markup"] is None

    second_message = FakeMessage()
    second = FakeCallback(f"authconfirm:{token}", message=second_message)
    await config_main.handle_callback(second, client, _settings())  # type: ignore[arg-type]
    assert len(client.confirm_calls) == 2
    assert "Не удалось подтвердить" in second_message.last_edit_text
    assert "использована" in second_message.last_edit_text


@pytest.mark.asyncio
async def test_auth_confirm_expired_token_error() -> None:
    token = "expired-token"
    client = FakeEngineClient()
    client.add_auth_token(token, expired=True)
    message = FakeMessage()
    callback = FakeCallback(f"authconfirm:{token}", message=message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось подтвердить" in message.last_edit_text
    assert "истёк" in message.last_edit_text


@pytest.mark.asyncio
async def test_auth_confirm_foreign_token_and_malformed_callbacks_do_not_crash() -> None:
    token = "foreign-token"
    client = FakeEngineClient()
    client.add_auth_token(token, expected_telegram_id=9999)
    message = FakeMessage()
    callback = FakeCallback(f"authconfirm:{token}", message=message, user_id=1001)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось подтвердить" in message.last_edit_text
    assert "другому аккаунту" in message.last_edit_text

    unknown_message = FakeMessage()
    unknown = FakeCallback("authconfirm:no-such-token", message=unknown_message)
    await config_main.handle_callback(unknown, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось подтвердить" in unknown_message.last_edit_text

    empty = FakeCallback("authconfirm:")
    await config_main.handle_callback(empty, client, _settings())  # type: ignore[arg-type]
    assert empty.answers
    assert empty.message is not None
    assert empty.message.edits

    garbage = FakeCallback("totally:unknown")
    await config_main.handle_callback(garbage, client, _settings())  # type: ignore[arg-type]
    assert garbage.answers

    bad_start = FakeMessage("/start auth_bad token with spaces")
    await config_main.handle_start(bad_start, client, _settings())  # type: ignore[arg-type]
    assert "некорректна" in bad_start.last_answer_text
    assert bad_start.answers[-1]["reply_markup"] is None


@pytest.mark.asyncio
async def test_auth_confirm_link_purpose_text() -> None:
    token = "link-token"
    client = FakeEngineClient()
    client.add_auth_token(token, purpose="link")
    message = FakeMessage()
    callback = FakeCallback(f"authconfirm:{token}", message=message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert "привязка Telegram подтверждена" in message.last_edit_text


# --- /code и cfg:code ---


@pytest.mark.asyncio
async def test_code_command_and_callback_one_time_reissue() -> None:
    client = FakeEngineClient()
    message = FakeMessage("/code")
    await config_main.handle_code(message, client, _settings())  # type: ignore[arg-type]
    assert client.code_calls == [
        {"telegram_id": 1001, "username": "owner", "name": "Владелец Организации"}
    ]
    code_answer = message.last_answer_text
    assert re.search(r"\b\d{6}\b", code_answer)
    assert "5 минут" in code_answer
    assert "одноразовый" in code_answer
    first_code = re.search(r"\b(\d{6})\b", code_answer)
    assert first_code is not None

    callback_message = FakeMessage()
    callback_message.from_user = SimpleNamespace(id=222222222, is_bot=True, username="config_bot")
    callback = FakeCallback("cfg:code", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert len(client.code_calls) == 2
    assert client.code_calls[1] == client.code_calls[0]
    second_match = re.search(r"\b(\d{6})\b", callback_message.last_answer_text)
    assert second_match is not None
    second_code = second_match.group(1)
    assert second_code != first_code.group(1)
    # Повторный запрос инвалидирует старый код, новый одноразовый.
    assert client.consume_auth_code(1001, first_code.group(1)) is False
    assert client.consume_auth_code(1001, second_code) is True
    assert client.consume_auth_code(1001, second_code) is False


@pytest.mark.asyncio
async def test_code_engine_error_is_handled() -> None:
    client = FakeEngineClient()
    client.errors["issue_auth_code"] = EngineError("Слишком частые запросы", 429)
    message = FakeMessage("/code")
    await config_main.handle_code(message, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось получить код для входа" in message.last_answer_text
    assert "Слишком частые запросы" in message.last_answer_text


# --- /link и cfg:connect ---


@pytest.mark.asyncio
async def test_link_command_and_callback_with_deep_link_and_hint() -> None:
    client = FakeEngineClient()
    message = FakeMessage("/link")
    await config_main.handle_link(message, client, _settings())  # type: ignore[arg-type]
    assert client.link_calls == [{"telegram_id": 1001}]
    text = message.last_answer_text
    assert "/link LINK123" in text
    assert "/chats" in text and "в этой группе" in text
    assert "https://t.me/EasyConturMod_bot?start=chat_LINK123" in text
    assert "@EasyConturMod_bot" in text
    assert "администратором в супергруппу" in text
    assert "права удалять сообщения и ограничивать участников" in text
    buttons = _buttons(message.answers[-1]["reply_markup"])
    assert buttons
    assert "Добавить @EasyConturMod_bot в чат" in buttons[0].text
    assert buttons[0].url == "https://t.me/EasyConturMod_bot?start=chat_LINK123"

    client.link_response = {
        "code": "CUSTOM1",
        "expires_in": 3600,
        "deep_link": None,
        "command_hint": "/link CUSTOM1",
        "moderator_bot_username": "CustomMod_bot",
    }
    callback_message = FakeMessage()
    callback = FakeCallback("cfg:connect", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    text2 = callback_message.last_answer_text
    assert "/link CUSTOM1" in text2
    assert "@CustomMod_bot" in text2
    assert callback_message.answers[-1]["reply_markup"] is None


@pytest.mark.asyncio
async def test_link_uses_default_moderator_username_when_missing() -> None:
    client = FakeEngineClient()
    client.link_response = {
        "code": "DEFCODE",
        "expires_in": 3600,
        "deep_link": "https://t.me/EasyConturMod_bot?start=chat_DEFCODE",
        "command_hint": "/link DEFCODE",
    }
    settings = _settings(moderator_username="")
    message = FakeMessage("/link")
    await config_main.handle_link(message, client, settings)  # type: ignore[arg-type]
    text = message.last_answer_text
    assert "@EasyConturMod_bot" in text
    assert "/link DEFCODE" in text


@pytest.mark.asyncio
async def test_link_engine_error_is_handled() -> None:
    client = FakeEngineClient()
    client.errors["config_chat_link_code"] = EngineError("Организация не выбрана", 400)
    message = FakeMessage("/link")
    await config_main.handle_link(message, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось создать код для подключения чата" in message.last_answer_text


# --- /panel и cfg:panel ---


@pytest.mark.asyncio
async def test_panel_command_and_callback_magic_link() -> None:
    client = FakeEngineClient()
    message = FakeMessage("/panel")
    await config_main.handle_panel(message, client, _settings())  # type: ignore[arg-type]
    assert client.panel_calls == [{"telegram_id": 1001}]
    text = message.last_answer_text
    assert "https://panel.easycontur.ru/magic/one-time-token" in text
    assert "5 минут" in text
    buttons = _buttons(message.answers[-1]["reply_markup"])
    assert buttons
    assert "Открыть панель" in buttons[0].text
    assert buttons[0].url == "https://panel.easycontur.ru/magic/one-time-token"

    callback_message = FakeMessage()
    callback_message.from_user = SimpleNamespace(id=222222222, is_bot=True)
    callback = FakeCallback("cfg:panel", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert len(client.panel_calls) == 2
    assert client.panel_calls[1] == {"telegram_id": 1001}
    assert callback_message.answers[-1]["disable_web_page_preview"] is True
    assert "https://panel.easycontur.ru/magic/one-time-token" in callback_message.last_answer_text

    client.errors["config_magic_link"] = EngineError("Доступ запрещён", 403)
    error_message = FakeMessage("/panel")
    await config_main.handle_panel(error_message, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось создать ссылку для входа в панель" in error_message.last_answer_text


# --- /org, /neworg, org:select ---


@pytest.mark.asyncio
async def test_org_command_lists_and_marks_active_organization() -> None:
    client = FakeEngineClient()
    message = FakeMessage("/org")
    await config_main.handle_org(message, client, _settings())  # type: ignore[arg-type]
    assert client.org_calls == [{"telegram_id": 1001}]
    text = message.last_answer_text
    assert "ООО Ромашка" in text
    assert "ИП Лютик" in text
    assert "Текущая организация: ООО Ромашка" in text
    assert "— активная" in text
    assert "/neworg <название>" in text
    markup = message.answers[-1]["reply_markup"]
    datas = _callback_datas(markup)
    assert "org:select:1" in datas
    assert "org:select:2" in datas
    assert "cfg:neworg" in datas
    active_button = next(
        button for button in _buttons(markup) if button.callback_data == "org:select:1"
    )
    assert "активная" in active_button.text


@pytest.mark.asyncio
async def test_org_select_callback_updates_message_and_handles_error() -> None:
    client = FakeEngineClient()
    callback_message = FakeMessage()
    callback = FakeCallback("org:select:2", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert client.select_org_calls == [{"telegram_id": 1001, "org_id": 2}]
    assert not client.org_calls
    assert "ИП Лютик #2 — активная" in callback_message.last_edit_text
    assert callback_message.edits[-1]["reply_markup"] is not None
    assert _callback_datas(callback_message.edits[-1]["reply_markup"]) == ["org:list"]

    client.errors["config_select_organization"] = EngineError(
        "Организация недоступна для этого пользователя", 403
    )
    error_message = FakeMessage()
    error_callback = FakeCallback("org:select:1", message=error_message)
    await config_main.handle_callback(error_callback, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось выбрать организацию" in error_message.last_edit_text
    assert "недоступна" in error_message.last_edit_text

    invalid = FakeCallback("org:select:abc")
    await config_main.handle_callback(invalid, client, _settings())  # type: ignore[arg-type]
    assert invalid.answers == ["Некорректная организация"]
    assert len(client.select_org_calls) == 2


@pytest.mark.asyncio
async def test_owner_card_and_rename_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    client = FakeEngineClient()
    card = {
        "org": client.organizations[0],
        "can_rename": True,
        "chats_count": 2,
        "recent_chats": [
            {"id": 7, "title": "Группа", "platform": "telegram"},
            {"id": 1, "title": None, "platform": "telegram"},
        ],
    }
    select = AsyncMock(return_value=card)
    rename = AsyncMock(return_value={**card, "org": {**card["org"], "name": "Новое имя"}})
    monkeypatch.setattr(client, "config_select_organization", select)
    monkeypatch.setattr(client, "config_rename_organization", rename, raising=False)
    message = FakeMessage()
    message.from_user.id = 9000
    for action in ("org:select:1", "org:rename:1"):
        callback = FakeCallback(action, message=message)
        await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    select.assert_awaited_once_with(1001, 1)
    assert "Подключено чатов: 2" in message.last_edit_text
    assert "Группа (telegram)" in message.last_edit_text and "Чат #1" in message.last_edit_text
    assert "org:rename:1" in _callback_datas(message.edits[-1]["reply_markup"])
    assert message.answers[-1]["reply_markup"].force_reply
    reply: Any = FakeMessage(" Новое имя ")
    reply.bot = SimpleNamespace(id=9000)
    reply.reply_to_message = FakeMessage(message.last_answer_text, user_id=9001)
    await config_main.handle_fallback(reply, client, _settings())  # type: ignore[arg-type]
    rename.assert_not_awaited()
    reply.reply_to_message.from_user.id = 9000
    await config_main.handle_fallback(reply, client, _settings())  # type: ignore[arg-type]
    rename.assert_awaited_once_with(1001, 1, "Новое имя")
    assert "Новое имя #1" in reply.last_answer_text
    back = FakeCallback("org:list", message=message)
    await config_main.handle_callback(back, client, _settings())  # type: ignore[arg-type]
    assert "ИП Лютик" in message.last_edit_text
    assert len(message.answers) == 1


@pytest.mark.asyncio
async def test_org_engine_error_is_handled() -> None:
    client = FakeEngineClient()
    client.errors["config_organizations"] = EngineError("Движок недоступен", 503)
    message = FakeMessage("/org")
    await config_main.handle_org(message, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось загрузить организации" in message.last_answer_text

    callback = FakeCallback("cfg:org")
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert callback.message is not None
    assert "Не удалось загрузить организации" in callback.message.last_answer_text


@pytest.mark.asyncio
async def test_neworg_creates_validates_and_handles_errors() -> None:
    client = FakeEngineClient()
    message = FakeMessage("/neworg Новая организация")
    await config_main.handle_neworg(message, client, _settings())  # type: ignore[arg-type]
    assert client.create_org_calls == [{"telegram_id": 1001, "name": "Новая организация"}]
    assert "Новая организация" in message.last_answer_text
    assert "создана" in message.last_answer_text
    assert any(org["name"] == "Новая организация" for org in client.organizations)

    empty = FakeMessage("/neworg   ")
    await config_main.handle_neworg(empty, client, _settings())  # type: ignore[arg-type]
    assert "Использование: /neworg" in empty.last_answer_text
    assert len(client.create_org_calls) == 1

    too_long = FakeMessage("/neworg " + "А" * 101)
    await config_main.handle_neworg(too_long, client, _settings())  # type: ignore[arg-type]
    assert "максимум 100" in too_long.last_answer_text
    assert len(client.create_org_calls) == 1

    client.errors["config_create_organization"] = EngineError("Лимит организаций", 400)
    failed = FakeMessage("/neworg Ещё одна")
    await config_main.handle_neworg(failed, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось создать организацию" in failed.last_answer_text
    assert "Лимит организаций" in failed.last_answer_text

    callback_message = FakeMessage()
    callback = FakeCallback("cfg:neworg", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert "/neworg <название>" in callback_message.last_answer_text
    assert len(client.create_org_calls) == 2


# --- dispatcher, run, commands ---


def test_build_dispatcher_is_importable_and_idempotent() -> None:
    first = config_main.build_dispatcher()
    second = config_main.build_dispatcher()
    assert first is not None
    assert second is not None
    assert first is not second
    assert first.sub_routers == [config_main.router]
    assert second.sub_routers == [config_main.router]
    assert config_main.router.callback_query.handlers
    assert config_main.router.message.handlers


@pytest.mark.asyncio
async def test_setup_commands_registers_required_commands() -> None:
    bot = FakeBot()
    await config_main.setup_commands(bot)  # type: ignore[arg-type]
    names = [command.command for command in bot.commands]
    assert names == ["neworg", "start", "code", "link", "panel", "org", "myorgs", "chats", "status"]
    assert names.index("neworg") < names.index("start")
    assert all(command.description for command in bot.commands)


@pytest.mark.asyncio
async def test_run_dry_run_and_empty_token_do_not_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_bot(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Bot не должен создаваться без запуска polling")

    monkeypatch.setattr(config_main, "Bot", fail_bot)
    settings = _settings()
    settings.bots_dry_run = True
    settings.telegram_config_bot_token = "secret-token-not-used"
    monkeypatch.setattr(config_main, "get_bot_settings", lambda: settings)
    await config_main.run()

    settings.bots_dry_run = False
    settings.telegram_config_bot_token = ""
    monkeypatch.setattr(config_main, "get_bot_settings", lambda: settings)
    with pytest.raises(SystemExit, match="TELEGRAM_CONFIG_BOT_TOKEN"):
        await config_main.run()


# --- EngineClient ---


@pytest.mark.asyncio
async def test_engine_client_new_methods_mock_transport() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "token": request.headers.get("X-Internal-Token"),
                "body": body,
            }
        )
        if request.url.path == "/internal/auth/code/issue":
            return httpx.Response(200, json={"code": "123456", "expires_in": 300})
        if request.url.path == "/internal/config/organizations":
            return httpx.Response(
                200,
                json={
                    "active_org_id": 1,
                    "organizations": [{"id": 1, "name": "Org"}],
                    "org": {"id": 1, "name": "Org"},
                },
            )
        return httpx.Response(200, json={"ok": True})

    client = EngineClient(
        "http://engine.test",
        "internal-secret",
        transport=httpx.MockTransport(handler),
    )
    try:
        confirmed = await client.confirm_auth_deeplink("auth-token", 1001, "owner", "Owner")
        issued = await client.issue_auth_code(1001, "owner", "Owner")
        organizations = await client.config_organizations(1001)
        created = await client.config_create_organization(1001, "Новая орг")
        selected = await client.config_select_organization(1001, 2)
    finally:
        await client.close()

    assert confirmed == {"ok": True}
    assert issued == {"code": "123456", "expires_in": 300}
    assert organizations["active_org_id"] == 1
    assert created == {"ok": True}
    assert selected == {"ok": True}

    assert [(r["method"], r["path"]) for r in requests] == [
        ("POST", "/internal/auth/deeplink/confirm"),
        ("POST", "/internal/auth/code/issue"),
        ("POST", "/internal/config/organizations"),
        ("POST", "/internal/config/organizations/create"),
        ("POST", "/internal/config/organizations/select"),
    ]
    assert all(r["token"] == "internal-secret" for r in requests)
    assert requests[0]["body"] == {
        "auth_token": "auth-token",
        "telegram_id": 1001,
        "username": "owner",
        "name": "Owner",
    }
    assert requests[1]["body"] == {
        "telegram_id": 1001,
        "username": "owner",
        "name": "Owner",
    }
    assert requests[2]["body"] == {"telegram_id": 1001}
    assert requests[3]["body"] == {"telegram_id": 1001, "name": "Новая орг"}
    assert requests[4]["body"] == {"telegram_id": 1001, "org_id": 2}


def test_settings_defaults_and_superadmin_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "BRAND_NAME",
        "TELEGRAM_MODERATOR_BOT_USERNAME",
        "TELEGRAM_CONFIG_BOT_USERNAME",
        "TELEGRAM_SUPPORT_BOT_USERNAME",
        "SUPERADMIN_TELEGRAM_IDS",
    ):
        monkeypatch.delenv(name, raising=False)
    defaults = bot_config.get_bot_settings()
    assert defaults.brand_name == "EasyContur"
    assert defaults.telegram_moderator_bot_username == "EasyConturMod_bot"
    assert defaults.telegram_config_bot_username == "EasyContur_app"
    assert defaults.telegram_support_bot_username == "EasyConturHelp_bot"
    assert defaults.superadmin_ids == ()

    monkeypatch.setenv("SUPERADMIN_TELEGRAM_IDS", "111, bad, 222,111, ")
    settings = bot_config.get_bot_settings()
    assert settings.superadmin_ids == (111, 222)
    assert bot_config.parse_superadmin_ids(None) == ()
    assert bot_config.parse_superadmin_ids("x, 42") == (42,)


# --- no-org onboarding, status, named buttons ---


@pytest.mark.asyncio
async def test_start_no_org_shows_onboarding_not_pending_status() -> None:
    client = FakeEngineClient()
    client.start_response = {
        "user_id": 77,
        "org": None,
        "organizations": [],
        "active_org_id": None,
        "role": "viewer",
        "brand": "EasyContur",
        "approval_required": True,
        "is_superadmin": False,
        "panel_link": "https://panel.easycontur.ru/login?token=x",
        "panel_url": "https://panel.easycontur.ru",
        "expires_in": 300,
    }
    message = FakeMessage("/start")
    await config_main.handle_start(message, client, _settings())  # type: ignore[arg-type]

    text = message.last_answer_text
    assert "Организация: не выбрана" in text
    assert "/neworg" in text
    assert "подайте заявку на организацию" in text
    assert "Статус: ожидает одобрения" not in text
    markup = message.answers[-1]["reply_markup"]
    datas = _callback_datas(markup)
    assert "cfg:neworg" in datas
    assert "cfg:status" in datas
    buttons = _buttons(markup)
    neworg_button = next(button for button in buttons if button.callback_data == "cfg:neworg")
    assert neworg_button.text == "Подать заявку на организацию"


@pytest.mark.asyncio
async def test_org_command_no_org_shows_create_button() -> None:
    client = FakeEngineClient()
    client.organizations = []
    client.active_org_id = None
    message = FakeMessage("/org")
    await config_main.handle_org(message, client, _settings())  # type: ignore[arg-type]

    text = message.last_answer_text
    assert "Текущая организация: не выбрана" in text
    assert "Организаций пока нет" in text
    assert "/neworg <название>" in text
    datas = _callback_datas(message.answers[-1]["reply_markup"])
    assert datas == ["cfg:neworg"]


@pytest.mark.asyncio
async def test_org_listing_shows_statuses_for_all_organizations() -> None:
    client = FakeEngineClient()
    message = FakeMessage("/org")
    await config_main.handle_org(message, client, _settings())  # type: ignore[arg-type]

    text = message.last_answer_text
    assert "ООО Ромашка #1 — активная (подтверждена)" in text
    assert "ИП Лютик #2 (ожидает одобрения суперадмина)" in text
    markup = message.answers[-1]["reply_markup"]
    datas = _callback_datas(markup)
    assert "org:select:1" in datas
    assert "org:select:2" in datas
    pending_button = next(
        button for button in _buttons(markup) if button.callback_data == "org:select:2"
    )
    assert "ожидает одобрения" in pending_button.text
    assert "#2" in pending_button.text


@pytest.mark.asyncio
async def test_stale_selection_never_uses_first_or_flagged_membership() -> None:
    client = FakeEngineClient()
    client.active_org_id = None
    client.start_response = _start_response(org=None, active_org_id=None)
    for handler in (config_main.handle_start, config_main.handle_status, config_main.handle_org):
        message = FakeMessage(user_id=987654321, username=None)
        await handler(message, client, _settings())  # type: ignore[arg-type]
        text = message.last_answer_text
        assert "не выбрана" in text and "Выберите организацию" in text
        assert "активная" not in text and "Роль:" not in text
        assert "***4321" in text and "987654321" not in text
        assert "cfg:connect" not in _callback_datas(message.answers[-1]["reply_markup"])
    assert "org:select:1" in _callback_datas(message.answers[-1]["reply_markup"])
    assert not client.select_org_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cfg:panel", "cfg:code"])
async def test_login_buttons_reject_wrong_recipient_or_bot(action: str) -> None:
    client = FakeEngineClient()
    message = FakeMessage(user_id=1001)
    message.from_user = SimpleNamespace(id=222222222, is_bot=True)
    for actor_id, is_bot in [(1002, False), (1001, True)]:
        callback = FakeCallback(action, message=message, user_id=actor_id)
        callback.from_user.is_bot = is_bot
        await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert not client.panel_calls and not client.code_calls and not message.answers


@pytest.mark.asyncio
async def test_status_and_link_buttons_use_callback_sender_not_bot() -> None:
    client = FakeEngineClient()
    message = FakeMessage(user_id=222222222)
    for action in ("cfg:connect", "cfg:status"):
        callback = FakeCallback(action, message=message, user_id=987654321)
        await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert client.org_calls == client.link_calls == [{"telegram_id": 987654321}]
    assert "***4321" in message.last_answer_text and "987654321" not in message.last_answer_text
    assert "ООО Ромашка #1" in message.last_answer_text


@pytest.mark.asyncio
async def test_chats_private_sender_scoped_listing_and_denials() -> None:
    calls = []
    org = {"name": "Тест", "id": 8, "status": "approved"}
    chat = {"title": "Новости", "platform": "telegram", "mode": "shadow", "stop_words": ["hidden"]}
    responses = [
        httpx.Response(200, json={"org": org, "chats": [chat]}),
        httpx.Response(200, json={"org": org, "chats": []}),
        httpx.Response(404, json={"detail": "Нет организации"}),
        httpx.Response(403, json={"detail": "hidden"}),
    ]

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/internal/config/chats"
        calls.append(json.loads(request.content))
        return responses.pop(0)

    client = EngineClient("http://engine.test", "test", transport=httpx.MockTransport(respond))
    try:
        group = FakeMessage("/chats", chat_type="supergroup")
        await config_main.handle_chats(group, client, _settings())
        assert not calls and not group.answers
        message = FakeMessage("/chats", user_id=987654321)
        for expected in ("Новости (telegram) — shadow", "чатов пока нет", "/myorgs", "/status"):
            await config_main.handle_chats(message, client, _settings())
            assert expected in message.last_answer_text
            assert "987654321" not in message.last_answer_text
            assert "hidden" not in message.last_answer_text
        assert "Тест #8" in message.answers[0]["text"]
        assert "/link" in message.answers[1]["text"]
        assert calls == [{"telegram_id": 987654321}] * 4
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_status_command_covers_no_org_pending_approved_and_errors() -> None:
    client = FakeEngineClient()
    client.organizations = []
    client.active_org_id = None
    no_org = FakeMessage("/status")
    await config_main.handle_status(no_org, client, _settings())  # type: ignore[arg-type]
    assert "Организация: не выбрана" in no_org.last_answer_text
    assert "/neworg" in no_org.last_answer_text

    client.organizations = [
        {
            "id": 1,
            "name": "ООО Ромашка",
            "slug": "romashka",
            "status": "approved",
            "role": "owner",
            "is_demo": False,
            "is_active": False,
        },
        {
            "id": 2,
            "name": "ИП Лютик",
            "slug": "lutik",
            "status": "pending",
            "role": "owner",
            "is_demo": False,
            "is_active": True,
        },
    ]
    client.active_org_id = 2
    pending = FakeMessage("/status")
    await config_main.handle_status(pending, client, _settings())  # type: ignore[arg-type]
    assert "ИП Лютик" in pending.last_answer_text
    assert "ожидает одобрения суперадмина" in pending.last_answer_text

    client.active_org_id = 1
    for org in client.organizations:
        org["is_active"] = org["id"] == 1
    approved = FakeMessage("/status")
    await config_main.handle_status(approved, client, _settings())  # type: ignore[arg-type]
    assert "ООО Ромашка" in approved.last_answer_text
    assert "подтверждена" in approved.last_answer_text

    client.errors["config_organizations"] = EngineError("Движок недоступен", 503)
    failed = FakeMessage("/status")
    await config_main.handle_status(failed, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось загрузить статус" in failed.last_answer_text
    assert "Движок недоступен" in failed.last_answer_text

    client.errors.clear()
    callback_message = FakeMessage()
    callback = FakeCallback("cfg:status", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert "ООО Ромашка" in callback_message.last_answer_text


@pytest.mark.asyncio
async def test_neworg_shows_pending_status_and_notification_hint() -> None:
    client = FakeEngineClient()
    message = FakeMessage("/neworg@EasyContur_app Заявка на модерацию")
    await config_main.handle_neworg(message, client, _settings())  # type: ignore[arg-type]

    assert client.create_org_calls == [{"telegram_id": 1001, "name": "Заявка на модерацию"}]
    text = message.last_answer_text
    assert "Заявка на модерацию" in text
    assert "создана" in text
    assert "Статус: ожидает одобрения суперадмина" in text
    assert "уведомление" in text
    assert "/status" in text


@pytest.mark.asyncio
async def test_all_named_menu_buttons_are_usable() -> None:
    client = FakeEngineClient()
    settings = _settings(superadmin_ids=(1001,))
    menu_callbacks = ("cfg:code", "cfg:connect", "cfg:panel", "cfg:org", "cfg:status")
    for callback_data in menu_callbacks:
        message = FakeMessage()
        callback = FakeCallback(callback_data, message=message)
        await config_main.handle_callback(callback, client, settings)  # type: ignore[arg-type]
        assert callback.answers, callback_data
        assert message.answers, callback_data

    neworg_message = FakeMessage()
    neworg_callback = FakeCallback("cfg:neworg", message=neworg_message)
    await config_main.handle_callback(neworg_callback, client, settings)  # type: ignore[arg-type]
    assert neworg_callback.answers
    assert "/neworg <название>" in neworg_message.last_answer_text
    assert "/status" in neworg_message.last_answer_text

    fallback = FakeMessage("произвольный текст")
    await config_main.handle_fallback(fallback, client, settings)  # type: ignore[arg-type]
    assert "/status" in fallback.last_answer_text
    assert "/neworg" in fallback.last_answer_text


# --- auth flow: edit failures and repeats ---


@pytest.mark.asyncio
async def test_auth_confirm_edit_failure_falls_back_to_answer_and_repeat_edits() -> None:
    token = "edit-failure-token"
    client = FakeEngineClient()
    client.add_auth_token(token, purpose="login")
    failed_edit_message = FakeMessage()
    failed_edit_message.fail_edit = True
    callback = FakeCallback(f"authconfirm:{token}", message=failed_edit_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]

    assert len(client.confirm_calls) == 1
    assert failed_edit_message.edits == []
    assert "Готово" in failed_edit_message.last_answer_text
    assert failed_edit_message.answers[-1]["reply_markup"] is None
    assert callback.answers

    repeat_message = FakeMessage()
    repeat = FakeCallback(f"authconfirm:{token}", message=repeat_message)
    await config_main.handle_callback(repeat, client, _settings())  # type: ignore[arg-type]
    assert len(client.confirm_calls) == 2
    assert "использована" in repeat_message.last_edit_text
    assert repeat_message.edits[-1]["has_reply_markup"] is True
    assert repeat_message.edits[-1]["reply_markup"] is None


@pytest.mark.asyncio
async def test_auth_confirm_without_message_still_confirms_and_answers() -> None:
    token = "no-message-token"
    client = FakeEngineClient()
    client.add_auth_token(token, purpose="link")
    callback = FakeCallback(f"authconfirm:{token}")
    callback.message = None
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert len(client.confirm_calls) == 1
    assert callback.answers


# --- secure superadmin inline decisions ---


@pytest.mark.asyncio
async def test_org_decision_approve_success_edits_message_and_removes_buttons() -> None:
    client = FakeEngineClient()
    settings = _settings(superadmin_ids=(1001,))
    message = FakeMessage("Заявка на организацию «ИП Лютик»")
    callback = FakeCallback("orgdecision:2:approve", message=message)
    await config_main.handle_callback(callback, client, settings)  # type: ignore[arg-type]

    assert client.decision_calls == [{"org_id": 2, "telegram_id": 1001, "decision": "approve"}]
    assert "Заявка на организацию" in message.last_edit_text
    assert "ИП Лютик" in message.last_edit_text
    assert "одобрена" in message.last_edit_text
    assert message.edits[-1]["has_reply_markup"] is True
    assert message.edits[-1]["reply_markup"] is None
    assert callback.answers[-1] == "Готово"


@pytest.mark.asyncio
async def test_org_decision_reject_success() -> None:
    client = FakeEngineClient()
    settings = _settings(superadmin_ids=(1001,))
    message = FakeMessage("Заявка")
    callback = FakeCallback("orgdecision:2:reject", message=message)
    await config_main.handle_callback(callback, client, settings)  # type: ignore[arg-type]

    assert client.decision_calls == [{"org_id": 2, "telegram_id": 1001, "decision": "reject"}]
    assert "отклонена" in message.last_edit_text
    assert message.edits[-1]["reply_markup"] is None


@pytest.mark.asyncio
async def test_org_decision_non_superadmin_is_blocked_without_engine_call() -> None:
    client = FakeEngineClient()
    message = FakeMessage("Заявка")
    callback = FakeCallback(
        "orgdecision:2:approve", message=message, user_id=2002, username="regular"
    )
    await config_main.handle_callback(callback, client, _settings(superadmin_ids=(1001,)))  # type: ignore[arg-type]

    assert client.decision_calls == []
    assert message.edits == []
    assert callback.answers[-1] == "Недостаточно прав"
    assert callback.answer_kwargs[-1].get("show_alert") is True


@pytest.mark.asyncio
async def test_org_decision_without_superadmin_allowlist_is_blocked() -> None:
    client = FakeEngineClient()
    message = FakeMessage("Заявка")
    callback = FakeCallback("orgdecision:2:approve", message=message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert client.decision_calls == []
    assert callback.answers[-1] == "Недостаточно прав"


@pytest.mark.asyncio
async def test_org_decision_malformed_callbacks_do_not_call_engine() -> None:
    client = FakeEngineClient()
    settings = _settings(superadmin_ids=(1001,))
    for data in (
        "orgdecision:",
        "orgdecision:2",
        "orgdecision:abc:approve",
        "orgdecision:2:maybe",
        "orgdecision:-1:approve",
        "orgdecision:0:approve",
        "orgdecision:2:approve:extra",
    ):
        message = FakeMessage("Заявка")
        callback = FakeCallback(data, message=message)
        await config_main.handle_callback(callback, client, settings)  # type: ignore[arg-type]
        assert callback.answers[-1] == "Некорректное действие", data
        assert message.edits == [], data
    assert client.decision_calls == []


@pytest.mark.asyncio
async def test_org_decision_transient_failure_keeps_buttons_and_retry_succeeds() -> None:
    client = FakeEngineClient()
    settings = _settings(superadmin_ids=(1001,))
    client.errors["config_organization_decision"] = EngineError("Движок недоступен", 503)
    message = FakeMessage("Заявка")
    callback = FakeCallback("orgdecision:2:approve", message=message)
    await config_main.handle_callback(callback, client, settings)  # type: ignore[arg-type]

    assert len(client.decision_calls) == 1
    assert "Не удалось применить решение" in message.last_edit_text
    assert "Попробуйте ещё раз" in message.last_edit_text
    assert message.edits[-1]["has_reply_markup"] is False
    assert callback.answers[-1] == "Ошибка"
    assert callback.answer_kwargs[-1].get("show_alert") is True

    client.errors.clear()
    retry_message = FakeMessage("Заявка")
    retry = FakeCallback("orgdecision:2:approve", message=retry_message)
    await config_main.handle_callback(retry, client, settings)  # type: ignore[arg-type]
    assert len(client.decision_calls) == 2
    assert "одобрена" in retry_message.last_edit_text
    assert retry_message.edits[-1]["has_reply_markup"] is True
    assert retry_message.edits[-1]["reply_markup"] is None
    assert retry.answers[-1] == "Готово"


@pytest.mark.asyncio
async def test_org_decision_repeat_409_and_engine_403_edit_and_remove_buttons() -> None:
    settings = _settings(superadmin_ids=(1001,))
    client = FakeEngineClient()
    client.errors["config_organization_decision"] = EngineError("Заявка уже рассмотрена", 409)
    repeat_message = FakeMessage("Заявка")
    repeat = FakeCallback("orgdecision:2:approve", message=repeat_message)
    await config_main.handle_callback(repeat, client, settings)  # type: ignore[arg-type]
    assert "Заявка уже рассмотрена" in repeat_message.last_edit_text
    assert repeat_message.last_edit_text.count("Заявка уже рассмотрена") == 1
    assert repeat_message.edits[-1]["has_reply_markup"] is True
    assert repeat_message.edits[-1]["reply_markup"] is None
    assert repeat.answers[-1] == "Заявка уже рассмотрена"

    client.errors["config_organization_decision"] = EngineError("Только для суперадмина", 403)
    denied_message = FakeMessage("Заявка")
    denied = FakeCallback("orgdecision:2:approve", message=denied_message)
    await config_main.handle_callback(denied, client, settings)  # type: ignore[arg-type]
    assert "Только для суперадмина" in denied_message.last_edit_text
    assert denied_message.edits[-1]["reply_markup"] is None
    assert denied.answer_kwargs[-1].get("show_alert") is True


@pytest.mark.asyncio
async def test_org_decision_edit_failure_and_missing_message_are_safe() -> None:
    client = FakeEngineClient()
    settings = _settings(superadmin_ids=(1001,))
    message = FakeMessage("Заявка")
    message.fail_edit = True
    callback = FakeCallback("orgdecision:2:approve", message=message)
    await config_main.handle_callback(callback, client, settings)  # type: ignore[arg-type]
    assert message.edits == []
    assert "одобрена" in message.last_answer_text
    assert message.answers[-1]["reply_markup"] is None
    assert callback.answers[-1] == "Готово"

    no_message = FakeCallback("orgdecision:2:reject")
    no_message.message = None
    await config_main.handle_callback(no_message, client, settings)  # type: ignore[arg-type]
    assert len(client.decision_calls) == 2
    assert no_message.answers[-1] == "Готово"


# --- notifications outbox delivery ---


@pytest.mark.asyncio
async def test_deliver_pending_notifications_sends_markup_and_reports_results() -> None:
    client = FakeEngineClient()
    client.notification_pending_items = [
        {
            "id": 10,
            "kind": "org_pending",
            "telegram_id": 1001,
            "user_id": 77,
            "org_id": 2,
            "text": "Новая заявка на организацию «ИП Лютик»",
            "buttons": [
                [
                    {"text": "Одобрить", "callback_data": "orgdecision:2:approve"},
                    {"text": "Отклонить", "callback_data": "orgdecision:2:reject"},
                ]
            ],
            "attempts": 0,
            "created_at": "2026-12-15T09:00:00+00:00",
        },
        {
            "id": 11,
            "kind": "org_approved",
            "telegram_id": 77,
            "user_id": 77,
            "org_id": 2,
            "text": "Организация одобрена",
            "buttons": [],
            "attempts": 0,
            "created_at": "2026-12-15T09:01:00+00:00",
        },
    ]
    bot = FakeBot()
    delivered = await config_main.deliver_pending_notifications(bot, client, limit=25)  # type: ignore[arg-type]

    assert delivered == 2
    assert client.notification_pending_calls == [25]
    assert len(bot.sent_messages) == 2
    first, second = bot.sent_messages
    assert first["chat_id"] == 1001
    assert first["text"] == "Новая заявка на организацию «ИП Лютик»"
    assert "parse_mode" not in first
    buttons = _buttons(first["reply_markup"])
    assert [(button.text, button.callback_data) for button in buttons] == [
        ("Одобрить", "orgdecision:2:approve"),
        ("Отклонить", "orgdecision:2:reject"),
    ]
    assert second["chat_id"] == 77
    assert "parse_mode" not in second
    assert "reply_markup" not in second
    assert client.notification_result_calls == [
        {"id": 10, "ok": True, "error": ""},
        {"id": 11, "ok": True, "error": ""},
    ]


@pytest.mark.asyncio
async def test_deliver_pending_notifications_reports_failures_per_item() -> None:
    client = FakeEngineClient()
    client.notification_pending_items = [
        {
            "id": 12,
            "telegram_id": 202,
            "text": "Первому",
            "buttons": [[{"text": "Одобрить", "callback_data": "orgdecision:5:approve"}]],
        },
        {
            "id": 13,
            "telegram_id": 203,
            "text": "Второму",
            "buttons": [],
        },
    ]
    bot = FakeBot()
    bot.send_errors[202] = RuntimeError("chat not found")
    delivered = await config_main.deliver_pending_notifications(bot, client)  # type: ignore[arg-type]

    assert delivered == 1
    assert [item["chat_id"] for item in bot.sent_messages] == [203]
    assert client.notification_result_calls == [
        {"id": 12, "ok": False, "error": "chat not found"},
        {"id": 13, "ok": True, "error": ""},
    ]


@pytest.mark.asyncio
async def test_deliver_pending_notifications_handles_empty_errors_and_report_failure() -> None:
    client = FakeEngineClient()
    bot = FakeBot()
    assert await config_main.deliver_pending_notifications(bot, client) == 0  # type: ignore[arg-type]

    client.errors["notifications_pending"] = EngineError("Движок недоступен", 503)
    assert await config_main.deliver_pending_notifications(bot, client) == 0  # type: ignore[arg-type]

    client.errors.clear()
    client.notification_pending_items = [
        {"id": 14, "telegram_id": 204, "text": "Текст", "buttons": []}
    ]
    client.errors["notification_result"] = EngineError("report failed", 500)
    delivered = await config_main.deliver_pending_notifications(bot, client)  # type: ignore[arg-type]
    assert delivered == 1
    assert len(bot.sent_messages) == 1


def test_notification_markup_skips_invalid_and_oversized_buttons() -> None:
    markup = config_main._notification_markup(
        [
            [
                {"text": "ok", "callback_data": "orgdecision:2:approve"},
                {"text": "too long", "callback_data": "x" * 65},
                "not-a-dict",
                {"text": "url", "url": "https://example.com"},
                {"callback_data": "no-text"},
            ],
            "bad-row",
            [],
        ]
    )
    buttons = _buttons(markup)
    assert [(button.text, button.callback_data, button.url) for button in buttons] == [
        ("ok", "orgdecision:2:approve", None),
        ("url", None, "https://example.com"),
    ]


# --- EngineClient: decision and notification outbox contract ---


@pytest.mark.asyncio
async def test_engine_client_decision_and_notification_contract() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "query": dict(request.url.params),
                "token": request.headers.get("X-Internal-Token"),
                "body": body,
            }
        )
        if request.url.path == "/internal/notifications/pending":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": 7,
                            "kind": "org_pending",
                            "telegram_id": 1001,
                            "text": "Заявка",
                            "buttons": [],
                        }
                    ]
                },
            )
        if request.url.path.endswith("/decision"):
            if request.content and json.loads(request.content)["decision"] == "reject":
                return httpx.Response(200, json={"ok": True, "status": "rejected"})
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "id": 5,
                    "org_id": 5,
                    "status": "approved",
                    "decision": "approve",
                    "org": {"id": 5, "name": "Org", "status": "approved"},
                    "message": "Организация одобрена",
                },
            )
        return httpx.Response(200, json={"ok": True, "id": 7, "status": "sent"})

    client = EngineClient(
        "http://engine.test",
        "internal-secret",
        transport=httpx.MockTransport(handler),
    )
    try:
        decided = await client.config_organization_decision(5, 1001, "approve")
        rejected = await client.decide_organization(5, 1001, "reject")
        pending = await client.notifications_pending(limit=20)
        reported = await client.notification_result(7, ok=True)
        with pytest.raises(ValueError):
            await client.config_organization_decision(5, 1001, "maybe")
    finally:
        await client.close()

    assert decided["status"] == "approved"
    assert decided["org"]["name"] == "Org"
    assert rejected["status"] == "rejected"
    assert pending["items"][0]["id"] == 7
    assert reported == {"ok": True, "id": 7, "status": "sent"}
    assert [(item["method"], item["path"]) for item in requests] == [
        ("POST", "/internal/config/organizations/5/decision"),
        ("POST", "/internal/config/organizations/5/decision"),
        ("GET", "/internal/notifications/pending"),
        ("POST", "/internal/notifications/7/result"),
    ]
    assert [item["token"] for item in requests] == ["internal-secret"] * 4
    assert requests[0]["body"] == {"telegram_id": 1001, "decision": "approve"}
    assert requests[1]["body"] == {"telegram_id": 1001, "decision": "reject"}
    assert requests[2]["query"] == {"limit": "20"}
    assert requests[3]["body"] == {"ok": True, "error": ""}


@pytest.mark.asyncio
async def test_engine_client_decision_error_detail_and_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "Заявка уже рассмотрена"})

    client = EngineClient(
        "http://engine.test",
        "internal-secret",
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(EngineError) as exc_info:
            await client.config_organization_decision(5, 1001, "approve")
    finally:
        await client.close()
    assert exc_info.value.status_code == 409
    assert "Заявка уже рассмотрена" in str(exc_info.value)


# --- integration review: exact labels, hidden controls, private chat ---


def _org(org_id: int, name: str, status: str, *, is_active: bool = False) -> dict[str, Any]:
    return {
        "id": org_id,
        "name": name,
        "slug": f"org-{org_id}",
        "status": status,
        "role": "owner",
        "is_demo": False,
        "is_active": is_active,
    }


@pytest.mark.asyncio
async def test_main_keyboard_no_org_exact_labels_and_hidden_controls() -> None:
    client = FakeEngineClient()
    client.start_response = _start_response(
        org=None,
        organizations=[],
        active_org_id=None,
        role="viewer",
        approval_required=True,
    )
    message = FakeMessage("/start")
    await config_main.handle_start(message, client, _settings())  # type: ignore[arg-type]

    markup = message.answers[-1]["reply_markup"]
    assert _button_texts(markup) == [
        "Подать заявку на организацию",
        "Код для входа в панель",
        "Открыть панель",
        "Статус",
    ]
    assert _callback_datas(markup) == [
        "cfg:neworg",
        "cfg:code",
        "cfg:panel",
        "cfg:status",
    ]
    assert "cfg:connect" not in _callback_datas(markup)
    text = message.last_answer_text
    assert "/neworg" in text
    assert "/link" not in text
    assert "Подключить чат" not in text
    _assert_no_emoji(text)
    for button in _buttons(markup):
        _assert_no_emoji(button.text)


@pytest.mark.asyncio
async def test_main_keyboard_pending_and_rejected_hide_chat_link() -> None:
    for status in ("pending", "rejected"):
        client = FakeEngineClient()
        org = _org(7, "ООО Заявка", status, is_active=True)
        client.start_response = _start_response(
            org=org,
            organizations=[org],
            active_org_id=7,
            approval_required=True,
        )
        message = FakeMessage("/start")
        await config_main.handle_start(message, client, _settings())  # type: ignore[arg-type]

        markup = message.answers[-1]["reply_markup"]
        assert _button_texts(markup) == [
            "Подать заявку на организацию",
            "Код для входа в панель",
            "Открыть панель",
            "Статус",
        ]
        assert "cfg:connect" not in _callback_datas(markup)
        assert "cfg:org" not in _callback_datas(markup)
        assert "ООО Заявка" in message.last_answer_text
        assert "/link" not in message.last_answer_text
        _assert_no_emoji(message.last_answer_text)
        for button in _buttons(markup):
            _assert_no_emoji(button.text)


@pytest.mark.asyncio
async def test_main_keyboard_pending_keeps_switching_with_other_approved() -> None:
    client = FakeEngineClient()
    pending = _org(7, "ООО Заявка", "pending", is_active=True)
    approved = _org(1, "ООО Ромашка", "approved", is_active=False)
    client.start_response = _start_response(
        org=pending,
        organizations=[pending, approved],
        active_org_id=7,
        approval_required=True,
    )
    message = FakeMessage("/start")
    await config_main.handle_start(message, client, _settings())  # type: ignore[arg-type]

    markup = message.answers[-1]["reply_markup"]
    assert _button_texts(markup) == [
        "Подать заявку на организацию",
        "Код для входа в панель",
        "Открыть панель",
        "Организации",
        "Статус",
    ]
    datas = _callback_datas(markup)
    assert "cfg:org" in datas
    assert "cfg:connect" not in datas
    assert "cfg:panel" in datas


@pytest.mark.asyncio
async def test_main_keyboard_approved_org_shows_connect_and_hides_apply() -> None:
    client = FakeEngineClient()
    message = FakeMessage("/start")
    await config_main.handle_start(message, client, _settings())  # type: ignore[arg-type]

    markup = message.answers[-1]["reply_markup"]
    assert _button_texts(markup) == [
        "Код для входа в панель",
        "Подключить чат",
        "Открыть панель",
        "Организации",
        "Статус",
    ]
    datas = _callback_datas(markup)
    assert "cfg:connect" in datas
    assert "cfg:neworg" not in datas
    assert "/link" in message.last_answer_text
    _assert_no_emoji(message.last_answer_text)
    for button in _buttons(markup):
        _assert_no_emoji(button.text)


@pytest.mark.asyncio
async def test_no_org_account_can_open_panel_via_new_panel_button() -> None:
    client = FakeEngineClient()
    client.start_response = _start_response(
        org=None, organizations=[], active_org_id=None, role="viewer"
    )
    callback_message = FakeMessage()
    callback = FakeCallback("cfg:panel", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert "https://panel.easycontur.ru/magic/one-time-token" in callback_message.last_answer_text
    assert "Открыть панель" in _button_texts(callback_message.answers[-1]["reply_markup"])


@pytest.mark.asyncio
async def test_generated_messages_and_buttons_are_emoji_free() -> None:
    client = FakeEngineClient()
    settings = _settings(superadmin_ids=(1001,))
    outputs: list[str] = []

    start_no_org = FakeMessage("/start")
    client.start_response = _start_response(org=None, organizations=[], active_org_id=None)
    await config_main.handle_start(start_no_org, client, settings)  # type: ignore[arg-type]
    outputs.append(start_no_org.last_answer_text)
    outputs.extend(_button_texts(start_no_org.answers[-1]["reply_markup"]))

    client.start_response = _start_response()
    for handler in (
        config_main.handle_start,
        config_main.handle_org,
        config_main.handle_status,
        config_main.handle_code,
        config_main.handle_link,
        config_main.handle_panel,
    ):
        message = FakeMessage("/command")
        await handler(message, client, settings)  # type: ignore[arg-type]
        for answer in message.answers:
            outputs.append(answer["text"])
            outputs.extend(_button_texts(answer.get("reply_markup")))

    neworg = FakeMessage("/neworg Новая")
    await config_main.handle_neworg(neworg, client, settings)  # type: ignore[arg-type]
    outputs.append(neworg.last_answer_text)

    fallback = FakeMessage("hello")
    await config_main.handle_fallback(fallback, client, settings)  # type: ignore[arg-type]
    outputs.append(fallback.last_answer_text)

    auth = FakeMessage("/start auth_bad-token")
    await config_main.handle_start(auth, client, settings)  # type: ignore[arg-type]
    outputs.append(auth.last_answer_text)
    outputs.extend(_button_texts(auth.answers[-1]["reply_markup"]))

    decision_message = FakeMessage("Заявка")
    decision = FakeCallback("orgdecision:2:approve", message=decision_message)
    await config_main.handle_callback(decision, client, settings)  # type: ignore[arg-type]
    outputs.append(decision_message.last_edit_text)

    for text in outputs:
        _assert_no_emoji(text)


@pytest.mark.asyncio
async def test_group_messages_are_ignored_and_do_not_leak_private_data() -> None:
    token = "group-auth-token"
    client = FakeEngineClient()
    client.add_auth_token(token, purpose="login")
    settings = _settings(superadmin_ids=(1001,))
    group = "supergroup"
    message_cases = (
        ("/start", config_main.handle_start),
        (f"/start auth_{token}", config_main.handle_start),
        ("/code", config_main.handle_code),
        ("/link", config_main.handle_link),
        ("/panel", config_main.handle_panel),
        ("/org", config_main.handle_org),
        ("/status", config_main.handle_status),
        ("/neworg Секретная организация", config_main.handle_neworg),
        ("случайный текст", config_main.handle_fallback),
    )
    for text, handler in message_cases:
        message = FakeMessage(text, chat_type=group)
        await handler(message, client, settings)  # type: ignore[arg-type]
        assert message.answers == [], text
        assert message.edits == [], text

    assert client.start_calls == []
    assert client.code_calls == []
    assert client.link_calls == []
    assert client.panel_calls == []
    assert client.org_calls == []
    assert client.create_org_calls == []
    assert client.confirm_calls == []


@pytest.mark.asyncio
async def test_group_callbacks_are_ignored_including_decisions_and_auth() -> None:
    token = "group-callback-token"
    client = FakeEngineClient()
    client.add_auth_token(token, purpose="login")
    settings = _settings(superadmin_ids=(1001,))
    for data in (
        "cfg:code",
        "cfg:connect",
        "cfg:panel",
        "cfg:org",
        "cfg:status",
        "cfg:neworg",
        "org:select:1",
        f"authconfirm:{token}",
        "orgdecision:2:approve",
        "orgdecision:2:reject",
    ):
        callback = FakeCallback(data, user_id=1001, chat_type="supergroup")
        await config_main.handle_callback(callback, client, settings)  # type: ignore[arg-type]
        assert callback.answers == [], data
        assert callback.message is not None, data
        assert callback.message.answers == [], data
        assert callback.message.edits == [], data

    assert client.code_calls == []
    assert client.link_calls == []
    assert client.panel_calls == []
    assert client.org_calls == []
    assert client.create_org_calls == []
    assert client.confirm_calls == []
    assert client.decision_calls == []


def test_private_chat_detection_helper() -> None:
    assert config_main._is_private_event(FakeMessage("x", chat_type="private"))
    assert not config_main._is_private_event(FakeMessage("x", chat_type="group"))
    assert not config_main._is_private_event(FakeMessage("x", chat_type="supergroup"))
    assert not config_main._is_private_event(FakeCallback("cfg:code", chat_type="group"))
    bare = SimpleNamespace(from_user=SimpleNamespace(id=1))
    assert config_main._is_private_event(bare)


@pytest.mark.asyncio
async def test_engine_error_messages_do_not_leak_tokens_or_secrets() -> None:
    settings = _settings(superadmin_ids=(1001,))
    settings.telegram_config_bot_token = "123456789:AAconfigBotSecretTokenValue"
    leak = (
        "https://api.telegram.org/bot987654321:AAtelegramSecretValue/sendMessage "
        "token=magicSecretQuery auth_authSecretValue /magic/magicSecretPath "
        f"Bearer bearerSecret {settings.telegram_config_bot_token}"
    )
    client = FakeEngineClient()
    client.errors["issue_auth_code"] = EngineError(leak, 500)
    code_message = FakeMessage("/code")
    await config_main.handle_code(code_message, client, settings)  # type: ignore[arg-type]
    text = code_message.last_answer_text
    for secret in (
        "AAtelegramSecretValue",
        "magicSecretQuery",
        "authSecretValue",
        "magicSecretPath",
        "bearerSecret",
        "AAconfigBotSecretTokenValue",
    ):
        assert secret not in text
    assert "***" in text

    client.errors["config_chat_link_code"] = EngineError(leak, 500)
    link_message = FakeMessage("/link")
    await config_main.handle_link(link_message, client, settings)  # type: ignore[arg-type]
    for secret in ("AAtelegramSecretValue", "magicSecretQuery", "AAconfigBotSecretTokenValue"):
        assert secret not in link_message.last_answer_text

    client.errors["config_organization_decision"] = EngineError(leak, 500)
    decision_message = FakeMessage("Заявка")
    decision = FakeCallback("orgdecision:2:approve", message=decision_message)
    await config_main.handle_callback(decision, client, settings)  # type: ignore[arg-type]
    for secret in ("AAtelegramSecretValue", "magicSecretQuery", "AAconfigBotSecretTokenValue"):
        assert secret not in decision_message.last_edit_text


@pytest.mark.asyncio
async def test_notification_errors_are_sanitized_and_not_duplicated() -> None:
    client = FakeEngineClient()
    client.notification_pending_items = [
        {
            "id": 20,
            "telegram_id": 301,
            "text": "Первое",
            "buttons": [],
        },
        {
            "id": 20,
            "telegram_id": 301,
            "text": "Дубликат",
            "buttons": [],
        },
        {
            "id": 21,
            "telegram_id": 302,
            "text": "Второе",
            "buttons": [],
        },
    ]
    bot = FakeBot()
    bot.send_errors[302] = RuntimeError(
        "https://api.telegram.org/bot123456789:AAoutboxSecretValue/sendMessage failed"
    )
    delivered = await config_main.deliver_pending_notifications(bot, client)  # type: ignore[arg-type]
    assert delivered == 1
    assert len(bot.sent_messages) == 1
    assert "AAoutboxSecretValue" not in client.notification_result_calls[1]["error"]
    assert "***" in client.notification_result_calls[1]["error"]

    client.notification_pending_items = [{"id": 22, "telegram_id": 303, "text": "Третье"}]
    client.errors["notification_result"] = EngineError("report failed", 500)
    bot2 = FakeBot()
    assert await config_main.deliver_pending_notifications(bot2, client) == 1  # type: ignore[arg-type]
    assert len(bot2.sent_messages) == 1
    client.errors.clear()
    assert await config_main.deliver_pending_notifications(bot2, client) == 0  # type: ignore[arg-type]
    assert len(bot2.sent_messages) == 1
    assert client.notification_result_calls[-1] == {"id": 22, "ok": True, "error": ""}

    # Неудачная отправка не помечается доставленной и может повториться.
    client.notification_pending_items = [{"id": 23, "telegram_id": 304, "text": "Четвёртое"}]
    bot3 = FakeBot()
    bot3.send_errors[304] = RuntimeError("temporary")
    assert await config_main.deliver_pending_notifications(bot3, client) == 0  # type: ignore[arg-type]
    bot3.send_errors.clear()
    assert await config_main.deliver_pending_notifications(bot3, client) == 1  # type: ignore[arg-type]
    assert len(bot3.sent_messages) == 1


def test_compose_passes_superadmin_allowlist_to_bot_and_engine() -> None:
    compose_path = Path(__file__).resolve().parents[2] / "docker-compose.yml"
    compose_text = compose_path.read_text(encoding="utf-8")
    assert compose_text.count("SUPERADMIN_TELEGRAM_IDS: ${SUPERADMIN_TELEGRAM_IDS:-}") >= 2
