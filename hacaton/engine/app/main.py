"""Точка входа FastAPI-движка."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import routes_bots_internal, routes_panel, routes_public
from app.cache.base import get_cache
from app.config import get_settings
from app.db import close_db


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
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
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(routes_public.router)
    application.include_router(routes_bots_internal.router)
    application.include_router(routes_panel.router)
    return application


app = create_app()
