"""Подключение к БД и фабрика сессий."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings
from app.models.entities import Base

logger = logging.getLogger("app.db.slow_query")

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def install_slow_query_logging(bind: object) -> None:
    """Логировать SQL-запросы медленнее DB_SLOW_QUERY_MS без параметров."""
    target = getattr(bind, "sync_engine", bind)
    if getattr(target, "_slow_query_logging_installed", False):
        return
    try:
        event.listen(target, "before_cursor_execute", _before_cursor_execute)
        event.listen(target, "after_cursor_execute", _after_cursor_execute)
        setattr(target, "_slow_query_logging_installed", True)  # noqa: B010
    except Exception:
        logger.debug("Не удалось установить slow-query listener", exc_info=False)


def _before_cursor_execute(
    conn: object,
    cursor: object,
    statement: str,
    parameters: object,
    context: object,
    executemany: bool,
) -> None:
    _ = (cursor, statement, parameters, context, executemany)
    info = getattr(conn, "info", None)
    if info is None:
        return
    stack = info.setdefault("_slow_query_stack", [])
    stack.append(time.perf_counter())


def _after_cursor_execute(
    conn: object,
    cursor: object,
    statement: str,
    parameters: object,
    context: object,
    executemany: bool,
) -> None:
    _ = (cursor, parameters, context, executemany)
    info = getattr(conn, "info", None)
    if info is None:
        return
    stack = info.get("_slow_query_stack")
    started = stack.pop() if stack else None
    if started is None:
        return
    threshold_ms = int(get_settings().db_slow_query_ms or 0)
    if threshold_ms <= 0:
        return
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if elapsed_ms >= threshold_ms:
        compact_sql = " ".join(str(statement).split())[:400]
        logger.warning(
            "db_slow_query duration_ms=%.1f threshold_ms=%s sql=%s",
            elapsed_ms,
            threshold_ms,
            compact_sql,
        )


def normalize_db_url(url: str) -> str:
    """Привести URL к асинхронному драйверу asyncpg."""
    if url.startswith("postgresql+asyncpg://"):
        return url
    if url.startswith("postgresql+psycopg://"):
        return url.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    return url


def sync_db_url(url: str) -> str:
    """Привести URL к синхронному драйверу psycopg для Alembic."""
    if url.startswith("postgresql+asyncpg://"):
        return url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    return url


def get_engine() -> AsyncEngine:
    global _engine, _session_factory
    if _engine is None:
        settings = get_settings()
        url = normalize_db_url(settings.database_url)
        _engine = create_async_engine(url, pool_pre_ping=True)
        install_slow_query_logging(_engine)
        _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _session_factory is not None
    return _session_factory


async def get_db() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def init_models(engine: AsyncEngine | None = None) -> None:
    target = engine or get_engine()
    async with target.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def close_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None


def set_engine_for_tests(engine: AsyncEngine) -> None:
    global _engine, _session_factory
    _engine = engine
    install_slow_query_logging(engine)
    _session_factory = async_sessionmaker(engine, expire_on_commit=False)


async def set_tenant_context(session: AsyncSession, org_id: int | None) -> None:
    """Жёстко закрепить tenant в транзакции PostgreSQL (SET LOCAL app.current_org_id)."""
    value = str(int(org_id)) if org_id is not None else ""
    await session.execute(
        text("SELECT set_config('app.current_org_id', :value, true)"), {"value": value}
    )


async def get_tenant_context(session: AsyncSession) -> str | None:
    value = await session.scalar(text("SELECT current_setting('app.current_org_id', true)"))
    return str(value) if value else None
