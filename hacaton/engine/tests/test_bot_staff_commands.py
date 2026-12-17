from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models.entities import AuditLog, Chat, ChatSettings, Organization
from app.services.stats import reveal_audit_details
from tests.conftest import INTERNAL_HEADERS
from tests.test_stage6_engine import _setup_chat


async def _command(
    client: AsyncClient, chat: str, command: str, *args: str, admin: bool = False
) -> dict[str, Any]:
    response = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={
            "platform": "telegram",
            "chat": {"external_id": chat},
            "actor": {"id": "10" if admin else "20", "is_admin": admin},
            "command": command,
            "args": args,
            "target": {"user_id": "30", "message_id": "45"},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_setlog_requires_separate_telegram_chat(client: AsyncClient) -> None:
    chat = "-82005"
    _, _, chat_id = await _setup_chat(client, chat)
    assert (await _command(client, chat, "setlog", "-82006", admin=True))["ok"]
    for args in [(), (chat,), ("0",), ("abc",), ("-82007", "extra")]:
        assert not (await _command(client, chat, "setlog", *args, admin=True))["ok"]
    async with get_session_factory()() as db:
        row = await db.get(Chat, chat_id)
        assert row is not None and row.log_chat_id == "-82006"


async def test_admin_grant_requires_live_admin_and_resolved_id(client: AsyncClient) -> None:
    chat = "-82004"
    _, _, chat_id = await _setup_chat(client, chat)
    for target in ({}, {"username": "name"}, {"user_id": "10"}, {"user_id": "-1"}):
        response = await client.post(
            "/internal/commands",
            headers=INTERNAL_HEADERS,
            json={
                "chat": {"external_id": chat},
                "actor": {"id": "10", "is_admin": True},
                "command": "botaddadmin",
                "target": target,
            },
        )
        assert response.status_code == 200 and not response.json()["ok"]
    assert not (await _command(client, chat, "botaddadmin"))["ok"]
    async with get_session_factory()() as db:
        settings = await db.get(ChatSettings, chat_id)
        assert settings is not None and not settings.admins
    granted = await _command(client, chat, "botaddadmin", admin=True)
    assert granted["ok"] and "ID: 30" in granted["text"]
    async with get_session_factory()() as db:
        settings = await db.get(ChatSettings, chat_id)
        assert settings is not None and settings.admins == ["30"]


async def test_bot_ranks_are_local_and_revocable(client: AsyncClient) -> None:
    chat = "-82001"
    _, _, chat_id = await _setup_chat(client, chat)
    await _setup_chat(client, "-82002")
    assert not (await _command(client, chat, "rank", "20", "senior"))["ok"]
    assert "Ранги не назначены" in (await _command(client, chat, "staff", admin=True))["text"]
    for args in [("20 OR 1=1", "helper"), ("20", "helper'; DROP TABLE chat_ranks;--")]:
        assert not (await _command(client, chat, "rank", *args, admin=True))["ok"]
    for args in [("@name", "helper"), ("0", "helper"), ("20", "admin"), ("20",)]:
        assert not (await _command(client, chat, "rank", *args, admin=True))["ok"]
    assert (await _command(client, chat, "/rank", "20", "helper", admin=True))["ok"]
    assert not (await _command(client, chat, "rank", "30", "senior"))["ok"]
    assert "30:" not in (await _command(client, chat, "staff", admin=True))["text"]
    assert "20: helper" in (await _command(client, chat, "staff"))["text"]
    assert not (await _command(client, "-82002", "staff"))["ok"]
    assert (await _command(client, chat, "!диаг"))["actions"][0]["type"] == "bot_diag"
    assert (await _command(client, chat, "warn"))["actions"][0]["type"] == "warn"
    assert not (await _command(client, chat, "mute", "10m"))["ok"]
    assert (await _command(client, chat, "rank", "20", "moderator", admin=True))["ok"]
    for command in ["mute", "unmute"]:
        args = ["10m"] if command == "mute" else []
        assert (await _command(client, chat, command, *args))["actions"][0]["type"] == command
    delete = await _command(client, chat, "del")
    assert [(a["type"], a["message_id"]) for a in delete["actions"]] == [("delete_message", "45")]
    for command in ["ban", "dryrun", "dm"]:
        assert not (await _command(client, chat, command))["ok"]
    assert (await _command(client, chat, "rank", "20", "senior", admin=True))["ok"]
    for command in ["ban", "unban", "kick"]:
        assert (await _command(client, chat, command))["actions"][0]["type"] == command
    for command in ["rank", "botaddadmin", "gban", "mode", "rules"]:
        assert not (await _command(client, chat, command, "20", "remove"))["ok"]
    assert (await _command(client, chat, "rank", "20", "remove", admin=True))["ok"]
    assert not (await _command(client, chat, "diag"))["ok"]
    assert (await _command(client, chat, "diag", admin=True))["actions"][0]["type"] == "bot_diag"

    async with get_session_factory()() as db:
        row = await db.get(Chat, chat_id)
        assert row is not None
        logs = await db.scalars(
            select(AuditLog)
            .where(AuditLog.org_id == row.org_id, AuditLog.action == "chat.rank")
            .order_by(AuditLog.id)
        )
        details = [reveal_audit_details(log.details) for log in logs]
        assert [d["rank"] for d in details] == ["helper", "moderator", "senior", None]
        assert all(
            d["chat_id"] == chat_id and d["actor_id"] == "10" and d["user_id"] == "20"
            for d in details
        )


async def test_bot_dryrun_respects_org_shadow_and_approval(client: AsyncClient) -> None:
    chat = "-82003"
    _, _, chat_id = await _setup_chat(client, chat)
    assert (await _command(client, chat, "rank", "20", "senior", admin=True))["ok"]
    assert not (await _command(client, chat, "dryrun", "bad"))["ok"]
    assert (await _command(client, chat, "dryrun", "on"))["ok"]
    assert (await _command(client, chat, "welcome", admin=True))["dry_run"] is True
    assert "Dry-run: on" in (await _command(client, chat, "dryrun", "status"))["text"]
    async with get_session_factory()() as db:
        row = await db.get(Chat, chat_id)
        assert row is not None and row.shadow_mode
        org = await db.get(Organization, row.org_id)
        assert org is not None
        org.shadow_mode = True
        await db.commit()
    assert "Dry-run: on" in (await _command(client, chat, "dryrun", "off"))["text"]
    async with get_session_factory()() as db:
        row = await db.get(Chat, chat_id)
        assert row is not None and not row.shadow_mode
        org = await db.get(Organization, row.org_id)
        assert org is not None and org.shadow_mode
        org.status = "pending"
        await db.commit()
    assert not (await _command(client, chat, "staff"))["ok"]
    assert not (await _command(client, chat, "dryrun", "on", admin=True))["ok"]
    assert not (await _command(client, chat, "rank", "20", "remove", admin=True))["ok"]
