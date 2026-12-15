"""Advisory-locked Alembic migration runner for a dedicated Compose entrypoint.

Usage:
    python scripts/run_migrations.py [--revision head]

The runner takes a PostgreSQL session advisory lock so concurrent replicas or
restarting containers never execute migrations simultaneously, then invokes
Alembic in-process and releases the lock.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.config import get_settings, verification_mode  # noqa: E402
from app.db import sync_db_url  # noqa: E402

MIGRATION_LOCK_NAME = "alembic_migrations"


def migration_lock_key(name: str = MIGRATION_LOCK_NAME) -> int:
    digest = hashlib.sha256(f"easycontur:{name}".encode()).digest()
    value = int.from_bytes(digest[:8], byteorder="big", signed=False)
    if value >= 1 << 63:
        value -= 1 << 64
    return value


def _database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        if verification_mode():
            raise RuntimeError("DATABASE_URL must be set explicitly during verification")
        url = get_settings().database_url
    return sync_db_url(url)


def alembic_config() -> Config:
    config = Config(str(ENGINE_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ENGINE_ROOT / "migrations"))
    return config


def run_migrations(revision: str = "head", *, url: str | None = None) -> None:
    sync_url = url or _database_url()
    key = migration_lock_key()
    engine = create_engine(sync_url, poolclass=NullPool)
    try:
        with engine.connect() as lock_conn:
            lock_conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
            lock_conn.commit()
            try:
                config = alembic_config()
                command.upgrade(config, revision)
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                lock_conn.commit()
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Alembic migrations under an advisory lock")
    parser.add_argument("--revision", default="head")
    args = parser.parse_args(argv)
    run_migrations(args.revision)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
