"""Ротация Fernet-секретов БД при смене primary-ключа ключницы.

Перед запуском задайте SECRET_KEY_RING — новый ключ первым (primary), старые
после него через запятую. Скрипт перешифрует все известные *_enc колонки в
формат primary-ключа; при --dry-run только покажет количество кандидатов.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.config import get_settings, verification_mode  # noqa: E402
from app.core.security import rotate_secret  # noqa: E402
from app.db import sync_db_url  # noqa: E402

ENCRYPTED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("organizations", "id", "llm_api_key_enc"),
    ("organizations", "id", "vk_group_token_enc"),
    ("organizations", "id", "vk_callback_secret_enc"),
    ("organizations", "id", "vk_confirmation_code_enc"),
    ("organizations", "id", "max_bot_token_enc"),
    ("organizations", "id", "tgstat_api_key_enc"),
    ("webhooks", "id", "secret_enc"),
    ("chat_settings", "chat_id", "lols_api_key_enc"),
    ("users", "id", "totp_secret_enc"),
)


def _database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        if verification_mode():
            raise RuntimeError("DATABASE_URL must be set explicitly during verification")
        url = get_settings().database_url
    return sync_db_url(url)


def rotate_all(*, dry_run: bool = False, url: str | None = None) -> dict[str, object]:
    engine = create_engine(url or _database_url(), poolclass=NullPool)
    stats: dict[str, int] = {}
    try:
        with engine.begin() as conn:
            for table, pk, column in ENCRYPTED_COLUMNS:
                rows = conn.execute(
                    text(
                        f'SELECT "{pk}", "{column}" FROM "{table}" '
                        f'WHERE "{column}" IS NOT NULL AND "{column}" <> \'\''
                    )
                ).all()
                rotated = 0
                for row_id, value in rows:
                    new_value = rotate_secret(str(value))
                    if not new_value or new_value == value:
                        continue
                    rotated += 1
                    if not dry_run:
                        conn.execute(
                            text(f'UPDATE "{table}" SET "{column}" = :value WHERE "{pk}" = :pk'),
                            {"value": new_value, "pk": row_id},
                        )
                stats[f"{table}.{column}"] = rotated
            rows = conn.execute(
                text("SELECT key, value FROM platform_settings WHERE key = 'llm'")
            ).all()
            platform_rotated = 0
            for key, value in rows:
                if not isinstance(value, dict):
                    continue
                enc = value.get("api_key_enc")
                if not isinstance(enc, str) or not enc:
                    continue
                rotated_value = rotate_secret(enc)
                if rotated_value and rotated_value != enc:
                    platform_rotated += 1
                    if not dry_run:
                        new_value = dict(value)
                        new_value["api_key_enc"] = rotated_value
                        conn.execute(
                            text(
                                "UPDATE platform_settings SET value = CAST(:value AS json) WHERE key = :key"
                            ),
                            {"value": json.dumps(new_value, ensure_ascii=False), "key": key},
                        )
            stats["platform_settings.llm.api_key_enc"] = platform_rotated
    finally:
        engine.dispose()
    return {"dry_run": dry_run, "rotated": stats}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rotate encrypted DB secrets to primary key")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    result = rotate_all(dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
