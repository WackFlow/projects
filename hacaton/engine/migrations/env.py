"""Окружение Alembic: берём URL из настроек приложения/окружения."""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import get_settings, verification_mode
from app.db import sync_db_url
from app.models.entities import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _sync_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        if verification_mode():
            raise RuntimeError("DATABASE_URL must be set explicitly during verification")
        url = get_settings().database_url
    return sync_db_url(url)


def run_migrations_offline() -> None:
    context.configure(
        url=_sync_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    url = _sync_url()
    configuration["sqlalchemy.url"] = url.replace(
        "postgresql+psycopg://", "postgresql+psycopg://", 1
    )
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        future=True,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
