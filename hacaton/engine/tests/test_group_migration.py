import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models.entities import Chat, ChatSettings, Organization
from tests.conftest import INTERNAL_HEADERS, provision_groups

PATH = "/internal/migrate-chat"
OLD = "-42"
NEW = "-1001234567890"
BODY = {"external_chat_id": OLD, "migrate_to_chat_id": NEW}


async def _org(slug: str) -> int:
    async with get_session_factory().begin() as session:
        org = Organization(name=slug, slug=slug, status="approved")
        session.add(org)
        await session.flush()
        return org.id


async def test_migration_keeps_binding_and_settings(client: AsyncClient) -> None:
    org_id = await _org("source")
    await provision_groups(org_id, OLD)
    async with get_session_factory().begin() as session:
        chat = await session.scalar(select(Chat).where(Chat.external_id == OLD))
        assert chat is not None
        chat_id = chat.id
        chat.log_chat_id = OLD
        settings = await session.get(ChatSettings, chat_id)
        assert settings is not None
        settings.rules_text = "Keep these rules"

    assert (await client.post(PATH, json=BODY)).status_code in {401, 403}
    for migrated in (True, False):
        response = await client.post(PATH, headers=INTERNAL_HEADERS, json=BODY)
        assert response.status_code == 200
        assert response.json() == {"migrated": migrated}
    async with get_session_factory()() as session:
        chat = await session.get(Chat, chat_id)
        assert chat is not None and chat.org_id == org_id
        assert chat.external_id == chat.log_chat_id == NEW
        assert await session.scalar(select(Chat.id).where(Chat.external_id == OLD)) is None
        settings = await session.get(ChatSettings, chat_id)
        assert settings is not None and settings.rules_text == "Keep these rules"


@pytest.mark.parametrize("foreign", [False, True])
async def test_migration_never_overwrites_destination(client: AsyncClient, foreign: bool) -> None:
    source = await _org("source")
    destination = await _org("destination") if foreign else source
    await provision_groups(source, OLD)
    await provision_groups(destination, NEW)
    stmt = select(Chat.id, Chat.org_id, Chat.external_id).order_by(Chat.id)
    async with get_session_factory()() as session:
        before = (await session.execute(stmt)).all()
    assert (await client.post(PATH, headers=INTERNAL_HEADERS, json=BODY)).status_code == 409
    async with get_session_factory()() as session:
        assert (await session.execute(stmt)).all() == before


async def test_migration_without_binding_creates_nothing(client: AsyncClient) -> None:
    response = await client.post(PATH, headers=INTERNAL_HEADERS, json=BODY)
    assert response.json() == {"migrated": False}
    async with get_session_factory()() as session:
        stmt = select(Chat.id).where(Chat.external_id.in_([OLD, NEW]))
        assert await session.scalar(stmt) is None
