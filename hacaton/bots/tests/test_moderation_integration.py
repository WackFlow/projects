"""Интеграция Telegram-модератора с реальным FastAPI-движком и БД.

Покрывает фактический путь бот -> EngineClient -> ASGI -> PostgreSQL:
подключение чата через /link <code>, обычное сообщение, фишинговый edit,
команды, join без username и список инцидентов для пользователя без username.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from aiogram import Bot
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from bots.common.engine_client import EngineClient
from bots.common.telegram import CachedAdminChecker, TelegramExecutor
from bots.telegram_moderator import main as moderator

ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = ROOT / "engine"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "dev-internal-token-change-me")


def _chat(chat_id: int = -100801, title: str = "Интеграционный чат") -> Any:
    return SimpleNamespace(id=chat_id, title=title, type="supergroup", username=None)


def _user(
    user_id: int,
    *,
    username: str | None = None,
    full_name: str = "Пользователь",
    is_bot: bool = False,
) -> Any:
    return SimpleNamespace(
        id=user_id,
        username=username,
        first_name=full_name,
        last_name=None,
        full_name=full_name,
        is_bot=is_bot,
        is_premium=False,
    )


def _message(
    *,
    chat: Any,
    from_user: Any,
    text: str | None = "",
    message_id: int = 1,
    reply_to_message: Any | None = None,
    new_chat_members: list[Any] | None = None,
) -> Any:
    return SimpleNamespace(
        chat=chat,
        from_user=from_user,
        sender_chat=None,
        text=text,
        caption=None,
        message_id=message_id,
        reply_to_message=reply_to_message,
        new_chat_members=new_chat_members,
        left_chat_member=None,
        entities=[],
        caption_entities=[],
        forward_origin=None,
        forward_from_chat=None,
        forward_from=None,
        forward_sender_name=None,
        is_automatic_forward=False,
        sticker=None,
    )


def _settings() -> Any:
    return SimpleNamespace(telegram_moderator_bot_username="mybot", brand_name="ChatShield")


class FakeBot:
    def __init__(self, bot_id: int = 999) -> None:
        self.id = bot_id
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.admin_ids: set[int] = set()

    async def _record(self, name: str, **kwargs: Any) -> Any:
        self.calls.append((name, kwargs))
        return SimpleNamespace(message_id=kwargs.get("message_id", 123))

    async def delete_message(self, **kwargs: Any) -> Any:
        return await self._record("delete_message", **kwargs)

    async def restrict_chat_member(self, **kwargs: Any) -> Any:
        return await self._record("restrict_chat_member", **kwargs)

    async def ban_chat_member(self, **kwargs: Any) -> Any:
        return await self._record("ban_chat_member", **kwargs)

    async def unban_chat_member(self, **kwargs: Any) -> Any:
        return await self._record("unban_chat_member", **kwargs)

    async def send_message(self, **kwargs: Any) -> Any:
        return await self._record("send_message", **kwargs)

    async def set_chat_permissions(self, **kwargs: Any) -> Any:
        return await self._record("set_chat_permissions", **kwargs)

    async def pin_chat_message(self, **kwargs: Any) -> Any:
        return await self._record("pin_chat_message", **kwargs)

    async def unpin_chat_message(self, **kwargs: Any) -> Any:
        return await self._record("unpin_chat_message", **kwargs)

    async def answer_callback_query(self, **kwargs: Any) -> Any:
        return await self._record("answer_callback_query", **kwargs)

    async def get_chat_administrators(self, **kwargs: Any) -> list[Any]:
        self.calls.append(("get_chat_administrators", kwargs))
        return [SimpleNamespace(user=SimpleNamespace(id=uid)) for uid in self.admin_ids]

    async def get_chat_member(self, **kwargs: Any) -> Any:
        self.calls.append(("get_chat_member", kwargs))
        user_id = int(kwargs["user_id"])
        if user_id == self.id:
            return SimpleNamespace(status="administrator", can_delete_messages=True)
        if user_id in self.admin_ids:
            return SimpleNamespace(
                status="administrator",
                can_delete_messages=True,
                can_restrict_members=True,
                can_pin_messages=True,
            )
        return SimpleNamespace(status="member")


@pytest.mark.asyncio
async def test_moderator_to_engine_link_defaults_messages_edit_commands_incidents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    default_db = "postgresql+asyncpg://postgres@localhost:5432/chat_shield_test"
    test_url = os.environ.get("TEST_DATABASE_URL") or default_db
    test_db_name = test_url.rsplit("/", 1)[-1].split("?", 1)[0]
    if not (test_db_name.endswith("_test") or "_verify" in test_db_name):
        raise RuntimeError(f"Unsafe test database name for verification: {test_db_name!r}")
    os.environ["DATABASE_URL"] = test_url

    from app.cache.base import MemoryCache, set_cache
    from app.config import get_settings
    from app.db import normalize_db_url, set_engine_for_tests
    from app.main import create_app
    from app.models.entities import (
        ActionExecution,
        AudienceEvent,
        Base,
        Chat,
        ChatSettings,
        Incident,
    )

    monkeypatch.setattr(get_settings(), "superadmin_telegram_ids", "555101")
    db_engine = create_async_engine(normalize_db_url(test_url), poolclass=NullPool)
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    set_engine_for_tests(db_engine)
    set_cache(MemoryCache())
    application = create_app()
    internal_headers = {"X-Internal-Token": os.environ["INTERNAL_SERVICE_TOKEN"]}
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    client: EngineClient | None = None
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application),
            base_url="http://engine.test",
        ) as api:
            started = await api.post(
                "/internal/config/start",
                headers=internal_headers,
                json={"telegram_id": 555101, "username": None, "name": "Владелец"},
            )
            assert started.status_code == 200, started.text
            start_data = started.json()
            assert start_data["org"] is None
            created = await api.post(
                "/internal/config/organizations/create",
                headers=internal_headers,
                json={"telegram_id": 555101, "name": "Интеграционная организация"},
            )
            assert created.status_code == 200, created.text
            assert created.json()["org"]["status"] == "approved"
            code_resp = await api.post(
                "/internal/config/chat-link-code",
                headers=internal_headers,
                json={"telegram_id": 555101},
            )
            assert code_resp.status_code == 200, code_resp.text
            link_code = code_resp.json()["code"]

        client = EngineClient(
            "http://engine.test",
            os.environ["INTERNAL_SERVICE_TOKEN"],
            transport=httpx.ASGITransport(app=application),
        )
        chat = _chat()
        bot = FakeBot()
        handler_bot = cast(Bot, bot)
        admin = _user(10, username=None, full_name="Админ")
        bot.admin_ids = {10}
        executor = TelegramExecutor(bot)
        checker = CachedAdminChecker(bot)

        # A stale startgroup payload must not spend the code or create a chat.
        await moderator.on_message(
            _message(chat=chat, from_user=admin, text=f"/start {link_code}", message_id=1),
            handler_bot,
            client,
            _settings(),
            executor,
            checker,
        )
        async with factory() as session:
            assert (
                await session.scalar(select(Chat).where(Chat.external_id == str(chat.id))) is None
            )
        await moderator.on_message(
            _message(chat=chat, from_user=admin, text=f"/link {link_code}", message_id=11),
            handler_bot,
            client,
            _settings(),
            executor,
            checker,
        )
        link_replies = [kw for name, kw in bot.calls if name == "send_message"]
        assert link_replies and "Чат подключён" in link_replies[-1]["text"]
        assert link_replies[-1]["chat_id"] == admin.id
        assert any(name == "delete_message" and kw["message_id"] == 11 for name, kw in bot.calls)
        bot.calls.clear()

        async with factory() as session:
            chat_row = (
                await session.execute(select(Chat).where(Chat.external_id == str(chat.id)))
            ).scalar_one()
            st = await session.get(ChatSettings, chat_row.id)
            assert st is not None
            assert chat_row.mode == "review"
            assert st.face_control["enabled"] is False
            assert st.face_control["captcha_enabled"] is False
            assert st.face_control["block_folder_invites"] is False
            assert st.antiraid["enabled"] is False

        # Обычное сообщение пользователя без username проходит без действий.
        author = _user(20, username=None, full_name="Без ника")
        await moderator.on_message(
            _message(
                chat=chat,
                from_user=author,
                text="Привет всем, как дела?",
                message_id=100,
            ),
            handler_bot,
            client,
            _settings(),
            executor,
            checker,
        )
        assert [kw for name, kw in bot.calls if name == "delete_message"] == []
        await moderator.on_message(
            _message(
                chat=chat,
                from_user=_user(30, username=None, full_name="Новичок"),
                text=None,
                message_id=101,
                new_chat_members=[_user(30, username=None, full_name="Новичок")],
            ),
            handler_bot,
            client,
            _settings(),
            executor,
            checker,
        )
        assert not any(
            name in {"ban_chat_member", "restrict_chat_member"} for name, _kw in bot.calls
        )

        # Правка обычного сообщения на фишинг создаёт инцидент и удаляет сообщение.
        phishing_text = (
            "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите данные на gosuslugi-pay.ru"
        )
        edit_message = _message(
            chat=chat,
            from_user=author,
            text=phishing_text,
            message_id=100,
        )
        await moderator.on_edited_message(
            edit_message,
            handler_bot,
            client,
            executor,
            checker,
        )
        deletes = [kw for name, kw in bot.calls if name == "delete_message"]
        assert [(kw["chat_id"], kw["message_id"]) for kw in deletes] == [(chat.id, 100)]

        async with factory() as session:
            incidents = list((await session.execute(select(Incident))).scalars().all())
            assert len(incidents) == 1
            incident = incidents[0]
            assert incident.username is None
            assert incident.platform_user_id == "20"
            assert incident.message_id == "100"
            assert incident.message_revision is not None
            assert incident.category == "PHISHING"
            assert incident.verdict in {"quarantine", "block", "review"}
            executions = list((await session.execute(select(ActionExecution))).scalars().all())
            assert any(
                row.action_type == "delete_message" and row.incident_id == incident.id
                for row in executions
            )
            audience = (
                await session.execute(
                    select(func.count())
                    .select_from(AudienceEvent)
                    .where(AudienceEvent.platform_user_id == "30")
                )
            ).scalar_one()
            assert int(audience) == 1

        # Повторная доставка того же edit не создаёт дубликат инцидента/действия.
        await moderator.on_edited_message(edit_message, handler_bot, client, executor, checker)
        assert len([kw for name, kw in bot.calls if name == "delete_message"]) == 1
        async with factory() as session:
            assert (
                await session.execute(select(func.count()).select_from(Incident))
            ).scalar_one() == 1

        # Команды от администратора без username доходят до движка и меняют настройки.
        await moderator.on_message(
            _message(chat=chat, from_user=admin, text="/mode auto", message_id=102),
            handler_bot,
            client,
            _settings(),
            executor,
            checker,
        )
        async with factory() as session:
            refreshed = await session.get(Chat, chat_row.id)
            assert refreshed is not None and refreshed.mode == "auto"

        check_reply_count = len([kw for name, kw in bot.calls if name == "send_message"])
        await moderator.on_message(
            _message(
                chat=chat,
                from_user=admin,
                text="/check Служба безопасности банка: сообщите код из СМС",
                message_id=103,
            ),
            handler_bot,
            client,
            _settings(),
            executor,
            checker,
        )
        check_replies = [kw for name, kw in bot.calls if name == "send_message"]
        assert len(check_replies) > check_reply_count
        assert "block" in check_replies[-1]["text"]

        reply_target = SimpleNamespace(message_id=100, from_user=author)
        await moderator.on_message(
            _message(
                chat=chat,
                from_user=admin,
                text="/warn\nспам",
                message_id=104,
                reply_to_message=reply_target,
            ),
            handler_bot,
            client,
            _settings(),
            executor,
            checker,
        )
        warn_replies = [kw for name, kw in bot.calls if name == "send_message"]
        assert len(warn_replies) == len(check_replies) + 1
        assert warn_replies[-1]["chat_id"] == chat.id
        assert "предупреждение №1. спам" in warn_replies[-1]["text"]
        async with factory() as session:
            warn_rows = list(
                (
                    await session.execute(
                        select(ActionExecution).where(ActionExecution.action_type == "warn")
                    )
                )
                .scalars()
                .all()
            )
            assert warn_rows and warn_rows[-1].ok is True

        # Инцидент с отсутствующим username виден и в панели, и в config API.
        magic_token = str(start_data["panel_link"]).split("token=", 1)[1]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application),
            base_url="http://engine.test",
        ) as api:
            magic_resp = await api.post("/api/panel/auth/magic", json={"token": magic_token})
            assert magic_resp.status_code == 200, magic_resp.text
            panel_token = magic_resp.json()["token"]
            panel_incidents = await api.get(
                "/api/panel/incidents",
                headers={"Authorization": f"Bearer {panel_token}"},
            )
            assert panel_incidents.status_code == 200, panel_incidents.text
            payload = panel_incidents.json()
            assert payload["total"] == 1
            item = payload["items"][0]
            assert item["username"] is None
            assert item["user_id"] == "20"
            assert item["category"] == "PHISHING"
            config_incidents = await api.post(
                "/internal/config/incidents",
                headers=internal_headers,
                json={"telegram_id": 555101, "after_id": 0, "limit": 10},
            )
            assert config_incidents.status_code == 200, config_incidents.text
            config_items = config_incidents.json()["incidents"]
            assert len(config_items) == 1
            assert config_items[0]["username"] is None
    finally:
        if client is not None:
            await client.close()
        await db_engine.dispose()
        set_cache(None)
