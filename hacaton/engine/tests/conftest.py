"""Общие фикстуры тестов движка: чистая тестовая БД и HTTP-клиент."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

# Verification isolation: set before importing app.* so no .env/credentials are loaded.
os.environ["HACATON_VERIFICATION"] = "1"
for _secret_env in (
    "LLM_API_KEY",
    "SMTP_HOST",
    "SMTP_FROM",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "TELEGRAM_MODERATOR_BOT_TOKEN",
    "TELEGRAM_CONFIG_BOT_TOKEN",
    "TELEGRAM_SUPPORT_BOT_TOKEN",
    "VK_GROUP_TOKEN",
    "MAX_BOT_TOKEN",
    "MALWAREBAZAAR_AUTH_KEY",
    "VIRUSTOTAL_API_KEY",
    "JWT_SECRET",
    "METRICS_TOKEN",
    "SECRET_KEY_RING",
    "CONTEXT_REDIS_URL",
):
    os.environ[_secret_env] = ""
os.environ["ENCRYPT_SENSITIVE_DATA"] = "false"
os.environ["METRICS_TOKEN"] = ""

os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "dev-internal-token-change-me")
_DEFAULT_TEST_DB = "postgresql+asyncpg://postgres@localhost:5432/chat_shield_verify"
_TEST_DB_RAW = os.environ.get("TEST_DATABASE_URL") or _DEFAULT_TEST_DB
os.environ["TEST_DATABASE_URL"] = _TEST_DB_RAW
os.environ["DATABASE_URL"] = _TEST_DB_RAW

from app.cache.base import MemoryCache, set_cache, set_context_cache  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import get_session_factory, normalize_db_url, set_engine_for_tests  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.entities import Base, Organization, User  # noqa: E402


def _assert_disposable_test_db(url: str) -> str:
    normalized = normalize_db_url(url)
    db_name = normalized.rsplit("/", 1)[-1].split("?", 1)[0]
    if not (db_name.endswith("_test") or "_verify" in db_name):
        raise RuntimeError(
            f"Unsafe test database name for verification: {db_name!r}; "
            "expected a *_test or *_verify database"
        )
    return normalized


TEST_DB = _assert_disposable_test_db(_TEST_DB_RAW)
INTERNAL_HEADERS = {
    "X-Internal-Token": os.getenv("INTERNAL_SERVICE_TOKEN", "dev-internal-token-change-me")
}


@pytest.fixture
def admin_telegram_id(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(get_settings(), "superadmin_telegram_ids", "900001")
    return 900001


@pytest.fixture
def mailbox(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    from app.services import email_otp

    sent: dict[str, str] = {}
    monkeypatch.setattr(get_settings(), "smtp_host", "localhost")
    monkeypatch.setattr(get_settings(), "smtp_from", "sender@example.com")
    monkeypatch.setattr(
        email_otp, "send_mail", lambda email, purpose, code: sent.update({email: code})
    )
    return sent


async def complete_onboarding(user_id: int, *, link: bool = True) -> None:
    async with get_session_factory().begin() as session:
        user = await session.get(User, user_id)
        assert user is not None
        user.email_verified_at = datetime.now(UTC)
        if link and user.telegram_id is None:
            user.telegram_id = 8_000_000_000 + user.id


async def approve_test_org(org_id: int) -> None:
    """Arrange an operational tenant in tests unrelated to the approval workflow."""
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None and org.status == "pending"
        org.status = "approved"
        assert org.owner_user_id is not None
        await complete_onboarding(org.owner_user_id)
        await session.commit()


async def provision_groups(org_id: int, *external_ids: str, title: str = "Test chat") -> None:
    """Arrange previously linked groups for tests unrelated to onboarding."""
    from app.services.event_service import get_or_create_chat

    async with get_session_factory().begin() as session:
        for external_id in external_ids:
            await get_or_create_chat(session, "telegram", external_id, title, org_id)


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    engine = create_async_engine(TEST_DB, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    set_engine_for_tests(engine)
    set_cache(MemoryCache())
    set_context_cache(MemoryCache())
    application = create_app()
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client
    await engine.dispose()
    set_cache(None)
    set_context_cache(None)
