"""Точка входа FastAPI-движка."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import (
    routes_actions,
    routes_bots_internal,
    routes_byok,
    routes_grids,
    routes_panel,
    routes_public,
)
from app.cache.base import get_cache
from app.config import get_settings
from app.core.logging_config import (
    RequestContextMiddleware,
    configure_json_logging,
)
from app.db import close_db, get_session_factory
from app.services.digest_service import run_digest_cycle
from app.services.maintenance_service import (
    run_db_maintenance_cycle,
    run_demo_cleanup_cycle,
    run_maintenance_cycle,
    run_retention_cycle,
    run_webhook_cycle,
)
from app.services.watchdog_service import run_watchdog_cycle

logger = logging.getLogger(__name__)
PURGE_INTERVAL_SECONDS = 300
MAINTENANCE_INTERVAL_SECONDS = 5
WEBHOOK_INTERVAL_SECONDS = 2
DEMO_CLEANUP_INTERVAL_SECONDS = 300
WATCHDOG_MIN_INTERVAL_SECONDS = 5


async def _maintenance_loop() -> None:
    while True:
        await asyncio.sleep(MAINTENANCE_INTERVAL_SECONDS)
        try:
            async with get_session_factory()() as session:
                await run_maintenance_cycle(session, get_cache())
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
                result = await run_retention_cycle(session)
                await session.commit()
            if result and any(result.values()):
                logger.info(
                    "Retention purge: инциденты=%s, вебхуки=%s, ingress=%s",
                    result.get("incidents_deleted", 0),
                    result.get("webhook_deliveries_deleted", 0),
                    result.get("ingress_receipts_deleted", 0),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Не удалось выполнить retention purge", exc_info=True)


async def _webhook_loop() -> None:
    while True:
        await asyncio.sleep(WEBHOOK_INTERVAL_SECONDS)
        try:
            async with get_session_factory()() as session:
                await run_webhook_cycle(session)
                await session.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Не удалось обработать очередь вебхуков", exc_info=True)


async def _db_maintenance_loop() -> None:
    while True:
        await asyncio.sleep(max(30, int(get_settings().db_maintenance_interval_seconds)))
        try:
            async with get_session_factory()() as session:
                result = await run_db_maintenance_cycle(session)
                await session.commit()
            if result:
                logger.info(
                    "DB maintenance: partitions created/pruned, rows=%s",
                    result.get("rows"),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Не удалось выполнить обслуживание БД", exc_info=True)


async def _digest_loop() -> None:
    while True:
        await asyncio.sleep(max(60, int(get_settings().digest_interval_seconds)))
        try:
            async with get_session_factory()() as session:
                result = await run_digest_cycle(session)
                await session.commit()
            if result and result.get("count"):
                logger.info("Incident digests generated: %s", result.get("generated"))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Не удалось сформировать дайджесты", exc_info=True)


async def _demo_cleanup_loop() -> None:
    while True:
        await asyncio.sleep(DEMO_CLEANUP_INTERVAL_SECONDS)
        try:
            async with get_session_factory()() as session:
                deleted = await run_demo_cleanup_cycle(session)
                await session.commit()
            if deleted:
                logger.info("Demo cleanup удалил демо-организаций: %s", deleted)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Не удалось выполнить очистку демо-организаций", exc_info=True)


async def _watchdog_loop() -> None:
    interval = max(
        WATCHDOG_MIN_INTERVAL_SECONDS, int(get_settings().watchdog_interval_seconds or 60)
    )
    while True:
        await asyncio.sleep(interval)
        try:
            async with get_session_factory()() as session:
                result = await run_watchdog_cycle(session)
                await session.commit()
            if result and (
                result.get("actions_recovered")
                or result.get("actions_stale_pending")
                or result.get("deliveries_stale_requeued")
                or result.get("captcha_deleted")
                or result.get("policy_repaired_chats")
            ):
                logger.info("Watchdog цикл завершён", extra={"event": "watchdog_cycle"})
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Не удалось выполнить watchdog-цикл", exc_info=True)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    configure_json_logging()
    purge_task = asyncio.create_task(_retention_purge_loop())
    maintenance_task = asyncio.create_task(_maintenance_loop())
    webhook_task = asyncio.create_task(_webhook_loop())
    demo_cleanup_task = asyncio.create_task(_demo_cleanup_loop())
    db_maintenance_task = asyncio.create_task(_db_maintenance_loop())
    digest_task = asyncio.create_task(_digest_loop())
    watchdog_task = asyncio.create_task(_watchdog_loop())
    try:
        yield
    finally:
        purge_task.cancel()
        maintenance_task.cancel()
        webhook_task.cancel()
        demo_cleanup_task.cancel()
        db_maintenance_task.cancel()
        digest_task.cancel()
        watchdog_task.cancel()
        with suppress(asyncio.CancelledError):
            await purge_task
        with suppress(asyncio.CancelledError):
            await maintenance_task
        with suppress(asyncio.CancelledError):
            await webhook_task
        with suppress(asyncio.CancelledError):
            await demo_cleanup_task
        with suppress(asyncio.CancelledError):
            await db_maintenance_task
        with suppress(asyncio.CancelledError):
            await digest_task
        with suppress(asyncio.CancelledError):
            await watchdog_task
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
        expose_headers=["X-Request-ID"],
    )
    application.add_middleware(RequestContextMiddleware)
    application.include_router(routes_public.router)
    application.include_router(routes_bots_internal.router)

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI normally echoes invalid input (including nested payloads and secrets).
        path = request.scope.get("path", "").rstrip("/")
        if "/auth/" in path:
            return JSONResponse({"detail": "Некорректные данные авторизации"}, status_code=422)
        if path.endswith(("/byok", "/byok/test", "/byok/models", "/llm")):
            return JSONResponse({"detail": "Некорректные настройки ИИ"}, status_code=422)
        if path.endswith("/integrations"):
            return JSONResponse({"detail": "Некорректные настройки интеграций"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    application.include_router(routes_panel.router)
    application.include_router(routes_byok.router)
    application.include_router(routes_grids.router)
    application.include_router(routes_actions.router)
    return application


app = create_app()
