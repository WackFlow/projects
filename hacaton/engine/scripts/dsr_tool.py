"""CLI для DSR: экспорт/удаление данных организации или platform_user_id.

Примеры:
    python scripts/dsr_tool.py export-org --org-id 1 --out org.json
    python scripts/dsr_tool.py export-user --org-id 1 --platform-user-id 12345
    python scripts/dsr_tool.py purge-user --org-id 1 --platform-user-id 12345 --yes
    python scripts/dsr_tool.py purge-org --org-id 1 --yes
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.config import get_settings, verification_mode  # noqa: E402
from app.db import normalize_db_url  # noqa: E402
from app.services.dsr_service import (  # noqa: E402
    export_org_data,
    export_platform_user_data,
    purge_org_data,
    purge_platform_user_data,
)


def _database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if url:
        return normalize_db_url(url)
    if verification_mode():
        raise RuntimeError("DATABASE_URL must be set explicitly during verification")
    return normalize_db_url(get_settings().database_url)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DSR export/purge tool")
    sub = parser.add_subparsers(dest="command", required=True)
    export_org = sub.add_parser("export-org")
    export_org.add_argument("--org-id", type=int, required=True)
    export_org.add_argument("--out", type=str, default="")
    export_user = sub.add_parser("export-user")
    export_user.add_argument("--org-id", type=int, required=True)
    export_user.add_argument("--platform-user-id", type=str, required=True)
    export_user.add_argument("--out", type=str, default="")
    purge_user = sub.add_parser("purge-user")
    purge_user.add_argument("--org-id", type=int, required=True)
    purge_user.add_argument("--platform-user-id", type=str, required=True)
    purge_user.add_argument("--yes", action="store_true")
    purge_org = sub.add_parser("purge-org")
    purge_org.add_argument("--org-id", type=int, required=True)
    purge_org.add_argument("--yes", action="store_true")
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> dict[str, object]:
    engine = create_async_engine(_database_url(), pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            if args.command == "export-org":
                result: dict[str, object] = await export_org_data(session, args.org_id)
            elif args.command == "export-user":
                result = await export_platform_user_data(
                    session, args.org_id, args.platform_user_id
                )
            elif args.command == "purge-user":
                if not args.yes:
                    raise RuntimeError("Для удаления данных требуется флаг --yes")
                counts = await purge_platform_user_data(session, args.org_id, args.platform_user_id)
                await session.commit()
                result = {"ok": True, "org_id": args.org_id, "counts": counts}
            elif args.command == "purge-org":
                if not args.yes:
                    raise RuntimeError("Для удаления данных требуется флаг --yes")
                counts = await purge_org_data(session, args.org_id)
                await session.commit()
                result = {"ok": True, "org_id": args.org_id, "counts": counts}
            else:
                raise RuntimeError(f"Неизвестная команда: {args.command}")
            if getattr(args, "out", ""):
                Path(args.out).write_text(  # noqa: ASYNC240
                    json.dumps(result, ensure_ascii=False, default=str, indent=2), encoding="utf-8"
                )
            return result
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = asyncio.run(run(args))
    print(json.dumps(result, ensure_ascii=False, default=str, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
