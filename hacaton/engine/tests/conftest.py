"""Общие фикстуры тестов движка: чистая тестовая БД и HTTP-клиент."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://postgres@localhost:5432/chat_shield_test"
)
os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "dev-internal-token-change-me")
os.environ["TELEGRAM_CONFIG_BOT_TOKEN"] = ""

from app.cache.base import MemoryCache, set_cache
from app.config import get_settings
from app.db import get_session_factory, normalize_db_url, set_engine_for_tests
from app.main import create_app
from app.models.entities import Base, Organization

TEST_DB = normalize_db_url(
    os.getenv("TEST_DATABASE_URL", "postgresql+asyncpg://postgres@localhost:5432/chat_shield_test")
)
INTERNAL_HEADERS = {
    "X-Internal-Token": os.getenv("INTERNAL_SERVICE_TOKEN", "dev-internal-token-change-me")
}


@pytest.fixture
def admin_telegram_id(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(get_settings(), "superadmin_telegram_ids", "900001")
    return 900001


async def approve_test_org(org_id: int) -> None:
    """Arrange an operational tenant in tests unrelated to the approval workflow."""
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None and org.status == "pending"
        org.status = "approved"
        await session.commit()


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    engine = create_async_engine(TEST_DB, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    set_engine_for_tests(engine)
    set_cache(MemoryCache())
    application = create_app()
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client
    await engine.dispose()
    set_cache(None)
