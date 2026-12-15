"""MVP-тесты бота-конфигуратора Этапа 5 (без реальных запросов в Telegram)."""

from __future__ import annotations

import copy
import json
import re
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from bots.common import config as bot_config
from bots.common.engine_client import EngineClient, EngineError
from bots.telegram_config import main as config_main

_KEEP = object()


class FakeMessage:
    def __init__(
        self,
        text: str = "",
        *,
        user_id: int = 1001,
        username: str | None = "owner",
        full_name: str = "Владелец Организации",
    ) -> None:
        self.text = text
        self.from_user = SimpleNamespace(
            id=user_id,
            username=username,
            first_name=full_name.split()[0] if full_name else None,
            last_name=None,
            full_name=full_name,
        )
        self.answers: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []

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
    ) -> None:
        self.data = data
        self.message = message or FakeMessage(
            user_id=user_id, username=username, full_name=full_name
        )
        self.from_user = SimpleNamespace(
            id=user_id,
            username=username,
            first_name=full_name.split()[0] if full_name else None,
            last_name=None,
            full_name=full_name,
        )
        self.answers: list[Any] = []

    async def answer(self, text: str | None = None, **kwargs: Any) -> bool:
        self.answers.append(text)
        return True


class FakeBot:
    def __init__(self) -> None:
        self.commands: list[Any] = []

    async def set_my_commands(self, commands: list[Any]) -> bool:
        self.commands = list(commands)
        return True


def _buttons(markup: Any) -> list[Any]:
    if markup is None:
        return []
    rows = getattr(markup, "inline_keyboard", None) or []
    return [button for row in rows for button in row]


def _callback_datas(markup: Any) -> list[str | None]:
    return [getattr(button, "callback_data", None) for button in _buttons(markup)]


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
    assert "ООО Ромашка" in text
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
    callback = FakeCallback("cfg:code", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert len(client.code_calls) == 2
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
    callback = FakeCallback("cfg:panel", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert len(client.panel_calls) == 2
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
    assert "✅" in active_button.text


@pytest.mark.asyncio
async def test_org_select_callback_updates_message_and_handles_error() -> None:
    client = FakeEngineClient()
    callback_message = FakeMessage()
    callback = FakeCallback("org:select:2", message=callback_message)
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
    assert client.select_org_calls == [{"telegram_id": 1001, "org_id": 2}]
    assert len(client.org_calls) == 1
    assert "ИП Лютик — активная" in callback_message.last_edit_text
    assert callback_message.edits[-1]["reply_markup"] is not None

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
async def test_org_engine_error_is_handled() -> None:
    client = FakeEngineClient()
    client.errors["config_organizations"] = EngineError("Движок недоступен", 503)
    message = FakeMessage("/org")
    await config_main.handle_org(message, client, _settings())  # type: ignore[arg-type]
    assert "Не удалось загрузить организации" in message.last_answer_text

    callback = FakeCallback("cfg:org")
    await config_main.handle_callback(callback, client, _settings())  # type: ignore[arg-type]
    assert callback.answers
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
    assert names == ["start", "code", "link", "panel", "org", "neworg"]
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
