"""Точка входа FastAPI-движка."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import routes_bots_internal, routes_grids, routes_panel, routes_public
from app.cache.base import get_cache
from app.config import get_settings
from app.db import close_db, get_session_factory
from app.services.stats import purge_expired_incidents
from app.services.webhook_service import process_pending_deliveries

logger = logging.getLogger(__name__)
PURGE_INTERVAL_SECONDS = 300
MAINTENANCE_INTERVAL_SECONDS = 5
WEBHOOK_INTERVAL_SECONDS = 2


async def _maintenance_loop() -> None:
    from app.services.audience_service import run_maintenance

    while True:
        await asyncio.sleep(MAINTENANCE_INTERVAL_SECONDS)
        try:
            async with get_session_factory()() as session:
                await run_maintenance(session, get_cache())
                await session.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Не удалось выполнить обслуживание этапа 6", exc_info=True)


async def _retention_purge_loop() -> None:
    while True:
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)
        try:
            async with get_session_factory()() as session:
                deleted = await purge_expired_incidents(session)
                await session.commit()
            if deleted:
                logger.info("Retention purge удалил просроченных инцидентов: %s", deleted)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Не удалось выполнить retention purge инцидентов", exc_info=True)


async def _webhook_loop() -> None:
    while True:
        await asyncio.sleep(WEBHOOK_INTERVAL_SECONDS)
        try:
            async with get_session_factory()() as session:
                await process_pending_deliveries(session)
                await session.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Не удалось обработать очередь вебхуков", exc_info=True)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    purge_task = asyncio.create_task(_retention_purge_loop())
    maintenance_task = asyncio.create_task(_maintenance_loop())
    webhook_task = asyncio.create_task(_webhook_loop())
    try:
        yield
    finally:
        purge_task.cancel()
        maintenance_task.cancel()
        webhook_task.cancel()
        with suppress(asyncio.CancelledError):
            await purge_task
        with suppress(asyncio.CancelledError):
            await maintenance_task
        with suppress(asyncio.CancelledError):
            await webhook_task
        await close_db()
        await get_cache().close()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=f"{settings.brand_name} Engine",
        version="1.0.0",
        description="Платформа ИИ-модерации и защиты чатов: L0–L2 конвейер, панель, боты.",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list or ["*"],
        allow_origin_regex=settings.cors_origin_regex or None,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(routes_public.router)
    application.include_router(routes_bots_internal.router)
    application.include_router(routes_panel.router)
    application.include_router(routes_grids.router)
    return application


app = create_app()
