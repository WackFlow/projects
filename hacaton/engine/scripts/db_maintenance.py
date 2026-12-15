"""DB maintenance CLI: monthly partitions, retention purges and session cleanup.

Usage (inside engine directory or via PYTHONPATH):
    python scripts/db_maintenance.py [--months-back 1 --months-ahead 3]
    python scripts/db_maintenance.py --retention-months 12 --now 2026-12-15T00:00:00+00:00

Runs under a PostgreSQL advisory lock (LOCK_DB_MAINTENANCE); if another worker
holds the lock the script exits successfully with ``{"skipped": true}``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.config import get_settings, verification_mode  # noqa: E402
from app.db import normalize_db_url  # noqa: E402
from app.services.maintenance_service import run_db_maintenance_cycle  # noqa: E402


def _database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if url:
        return normalize_db_url(url)
    if verification_mode():
        raise RuntimeError("DATABASE_URL must be set explicitly during verification")
    return normalize_db_url(get_settings().database_url)


def _parse_now(raw: str | None) -> datetime | None:
    if not raw:
        return None
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="EasyContur DB maintenance")
    parser.add_argument("--months-back", type=int, default=None)
    parser.add_argument("--months-ahead", type=int, default=None)
    parser.add_argument("--retention-months", type=int, default=None)
    parser.add_argument("--now", type=str, default=None)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print computed partition window without touching the database",
    )
    return parser.parse_args(argv)


def dry_run_payload(args: argparse.Namespace) -> dict[str, object]:
    from app.services.db_partitions import PARTITIONED_TABLES, month_bounds, partition_name

    settings = get_settings()
    now = _parse_now(args.now) or datetime.now(UTC)
    back = settings.db_partition_months_back if args.months_back is None else args.months_back
    ahead = settings.db_partition_months_ahead if args.months_ahead is None else args.months_ahead
    keep = (
        settings.db_partition_retention_months
        if args.retention_months is None
        else args.retention_months
    )
    months = month_bounds(now, months_back=back, months_ahead=ahead)
    return {
        "now": now.isoformat(),
        "months_back": back,
        "months_ahead": ahead,
        "retention_months": keep,
        "partitions": {
            table: [partition_name(table, month) for month in months]
            for table in PARTITIONED_TABLES
        },
        "cutoff": (now - timedelta(days=int(keep) * 30)).isoformat(),
    }


async def run(args: argparse.Namespace) -> dict[str, object] | None:
    if args.dry_run:
        return dry_run_payload(args)
    engine = create_async_engine(_database_url(), pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            result = await run_db_maintenance_cycle(
                session,
                now=_parse_now(args.now),
                months_back=args.months_back,
                months_ahead=args.months_ahead,
                retention_months=args.retention_months,
            )
            await session.commit()
        return result
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = asyncio.run(run(args))
    payload: dict[str, object]
    if result is None:
        payload = {"skipped": True, "reason": "db_maintenance advisory lock is busy"}
    else:
        payload = result
    print(json.dumps(payload, ensure_ascii=False, default=str, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
